// Stage 2 test: can a root program on iOS 12 capture the screen, encode it with the hardware H.264 encoder,
// and draw a dot above every app? No network, no settings changed, always exits by itself.
//
//   probe info
//   probe enc <width> <height> <seconds> <fb|ca> [output.h264]   run flat out, print frames per second
//   probe live <width> <height> <seconds> [output.h264]          encode only when the screen changes
//   probe buffers <seconds>                                      find the screen's buffers and count their changes
//   probe counter <seconds> <0|1>                                screen updates a second; 1: while capturing each one
//   probe surfaces <seconds>                                     every surface we can open, and which ones change
//   probe clipsave | cliprestore <file>                          keep the clipboard safe during a test
//   probe fast [on|off]                                          check or toggle Reduce Transparency & Reduce Motion
//   probe dot <seconds>                                          moving dot
#import <Foundation/Foundation.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <IOSurface/IOSurfaceRef.h>
#import <QuartzCore/QuartzCore.h>
#import <VideoToolbox/VideoToolbox.h>
#include <dlfcn.h>
#include <mach/mach_time.h>
#include <stdatomic.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

typedef void *FBRef, *AccelRef;
static int (*FBGetMainDisplay)(FBRef *);
static int (*FBGetLayerDefaultSurface)(FBRef, int, IOSurfaceRef *);
static int (*AccelCreate)(CFAllocatorRef, int, AccelRef *);
static unsigned (*AccelTransfer)(AccelRef, IOSurfaceRef, IOSurfaceRef, void *, void *, void *, void *);
static void (*CARender)(int, CFStringRef, IOSurfaceRef, int, int);

static double now(void) {
    static mach_timebase_info_data_t tb;
    if (!tb.denom) mach_timebase_info(&tb);
    return (double)mach_absolute_time() * tb.numer / tb.denom / 1e9;
}
static double cpu(void) {
    struct rusage u;
    getrusage(RUSAGE_SELF, &u);
    return u.ru_utime.tv_sec + u.ru_stime.tv_sec + (u.ru_utime.tv_usec + u.ru_stime.tv_usec) / 1e6;
}
static void *sym(const char *lib, const char *name) {
    void *h = dlopen(lib, RTLD_NOW), *p = h ? dlsym(h, name) : NULL;
    if (!p) printf("missing %s (%s)\n", name, h ? "not in library" : "library did not load");
    return p;
}
static BOOL loadFunctions(void) {
    const char *fb = "/System/Library/PrivateFrameworks/IOMobileFramebuffer.framework/IOMobileFramebuffer";
    const char *ac = "/System/Library/PrivateFrameworks/IOSurfaceAccelerator.framework/IOSurfaceAccelerator";
    FBGetMainDisplay = sym(fb, "IOMobileFramebufferGetMainDisplay");
    FBGetLayerDefaultSurface = sym(fb, "IOMobileFramebufferGetLayerDefaultSurface");
    AccelCreate = sym(ac, "IOSurfaceAcceleratorCreate");
    AccelTransfer = sym(ac, "IOSurfaceAcceleratorTransferSurface");
    CARender = sym("/System/Library/Frameworks/QuartzCore.framework/QuartzCore", "CARenderServerRenderDisplay");
    return FBGetMainDisplay && FBGetLayerDefaultSurface && AccelCreate && AccelTransfer;
}
static IOSurfaceRef screenSurface(void) {
    FBRef fb = NULL;
    IOSurfaceRef s = NULL;
    int a = FBGetMainDisplay(&fb), b = fb ? FBGetLayerDefaultSurface(fb, 0, &s) : -1;
    if (!s) { printf("no screen surface: display=%#x surface=%#x\n", a, b); return NULL; }
    uint32_t f = IOSurfaceGetPixelFormat(s);
    printf("screen %zux%zu format %c%c%c%c\n", IOSurfaceGetWidth(s), IOSurfaceGetHeight(s),
           f >> 24, f >> 16 & 255, f >> 8 & 255, f & 255);
    return s;
}

// --- encoder ------------------------------------------------------------------------------------
static atomic_int encoded, failed, lastError;
static atomic_long bytesOut;
static double latencySum;          // only touched in the encoder callback, which is serial
static dispatch_semaphore_t slots; // at most 3 frames waiting in the encoder
static FILE *outFile;

static void writeNal(const uint8_t *p, size_t n) {
    static const uint8_t start[4] = {0, 0, 0, 1};
    if (outFile) { fwrite(start, 1, 4, outFile); fwrite(p, 1, n, outFile); }
}
static void onEncoded(void *ctx, void *frame, OSStatus st, VTEncodeInfoFlags flags, CMSampleBufferRef sb) {
    double *t0 = frame;
    if (st || !sb) {
        atomic_fetch_add(&failed, 1);
        atomic_store(&lastError, (int)st);
    } else {
        latencySum += now() - *t0;
        atomic_fetch_add(&encoded, 1);
        CMBlockBufferRef bb = CMSampleBufferGetDataBuffer(sb);
        size_t len = CMBlockBufferGetDataLength(bb);
        atomic_fetch_add(&bytesOut, (long)len);
        CFArrayRef at = CMSampleBufferGetSampleAttachmentsArray(sb, false);
        BOOL key = !at || !CFArrayGetCount(at) ||
                   !CFDictionaryContainsKey(CFArrayGetValueAtIndex(at, 0), kCMSampleAttachmentKey_NotSync);
        if (outFile) {
            const uint8_t *p; size_t n;
            CMFormatDescriptionRef fd = CMSampleBufferGetFormatDescription(sb);
            for (size_t i = 0; key && i < 2; i++)
                if (!CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fd, i, &p, &n, NULL, NULL)) writeNal(p, n);
            uint8_t *data = malloc(len);
            if (!CMBlockBufferCopyDataBytes(bb, 0, len, data))
                for (size_t o = 0; o + 4 <= len;) {
                    size_t l = (size_t)data[o] << 24 | data[o + 1] << 16 | data[o + 2] << 8 | data[o + 3];
                    if (l > len - o - 4) break;
                    writeNal(data + o + 4, l);
                    o += 4 + l;
                }
            free(data);
        }
    }
    free(t0);
    dispatch_semaphore_signal(slots);
}
static void set(VTCompressionSessionRef s, CFStringRef k, CFTypeRef v) {
    OSStatus e = VTSessionSetProperty(s, k, v);
    if (e) printf("setting %s: %d\n", CFStringGetCStringPtr(k, kCFStringEncodingUTF8) ?: "?", (int)e);
}
static void show(VTCompressionSessionRef s, CFStringRef k) {
    CFTypeRef v = NULL;
    OSStatus e = VTSessionCopyProperty(s, k, NULL, &v);
    printf("%s = %s\n", [(id)k UTF8String], v ? [[(id)v description] UTF8String]
                                              : [[NSString stringWithFormat:@"(not reported, %d)", (int)e] UTF8String]);
    if (v) CFRelease(v);
}

static int encode(int w, int h, double secs, BOOL useCA, BOOL live, const char *path) {
    if (!loadFunctions() || (useCA && !CARender)) return 1;
    IOSurfaceRef screen = screenSurface();
    AccelRef accel = NULL;
    int ar = AccelCreate(NULL, 0, &accel);
    if (!screen || !accel) { printf("accelerator %#x\n", ar); return 1; }

    IOSurfaceRef full = NULL;
    if (useCA) {
        size_t sw = IOSurfaceGetWidth(screen), sh = IOSurfaceGetHeight(screen), row = (sw * 4 + 63) & ~63ul;
        full = IOSurfaceCreate((CFDictionaryRef)@{(id)kIOSurfaceWidth: @(sw), (id)kIOSurfaceHeight: @(sh),
            (id)kIOSurfaceBytesPerElement: @4, (id)kIOSurfaceBytesPerRow: @(row),
            (id)kIOSurfaceAllocSize: @(row * sh), (id)kIOSurfacePixelFormat: @(kCVPixelFormatType_32BGRA)});
        if (!full) { printf("could not make the full-size surface\n"); return 1; }
    }

    CVPixelBufferPoolRef pool = NULL;
    NSDictionary *want = @{(id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_32BGRA),
        (id)kCVPixelBufferWidthKey: @(w), (id)kCVPixelBufferHeightKey: @(h),
        (id)kCVPixelBufferIOSurfacePropertiesKey: @{}};
    CVPixelBufferPoolCreate(NULL, NULL, (CFDictionaryRef)want, &pool);

    VTCompressionSessionRef s = NULL;
    OSStatus st = VTCompressionSessionCreate(NULL, w, h, kCMVideoCodecType_H264, NULL, (CFDictionaryRef)want, NULL,
                                             onEncoded, NULL, &s);
    printf("encoder create: %d\n", (int)st);
    if (st || !s) return 2;
    set(s, kVTCompressionPropertyKey_RealTime, kCFBooleanTrue);
    set(s, kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse);
    set(s, kVTCompressionPropertyKey_ProfileLevel, kVTProfileLevel_H264_Baseline_AutoLevel);
    set(s, kVTCompressionPropertyKey_AverageBitRate, (CFNumberRef)@8000000);
    set(s, kVTCompressionPropertyKey_ExpectedFrameRate, (CFNumberRef)@60);
    set(s, kVTCompressionPropertyKey_MaxKeyFrameInterval, (CFNumberRef)@120);
    st = VTCompressionSessionPrepareToEncodeFrames(s);
    printf("encoder prepare: %d\n", (int)st);
    show(s, CFSTR("EncoderID"));
    show(s, CFSTR("UsingHardwareAcceleratedVideoEncoder"));

    if (path) outFile = fopen(path, "wb");
    slots = dispatch_semaphore_create(3);
    double t0 = now(), c0 = cpu(), capture = 0;
    int sent = 0, transferErrors = 0;
    uint32_t seed = IOSurfaceGetSeed(screen) - 1;
    while (now() - t0 < secs) @autoreleasepool {
        if (live) {
            uint32_t n = IOSurfaceGetSeed(screen);
            if (n == seed) { usleep(1000); continue; }
            seed = n;
        }
        if (dispatch_semaphore_wait(slots, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC))) {
            printf("encoder stopped answering\n");
            break;
        }
        double *start = malloc(sizeof *start);
        *start = now();
        CVPixelBufferRef pb = NULL;
        if (CVPixelBufferPoolCreatePixelBuffer(NULL, pool, &pb)) { printf("no pixel buffer\n"); free(start); break; }
        if (useCA) CARender(0, CFSTR("LCD"), full, 0, 0);
        if (AccelTransfer(accel, useCA ? full : screen, CVPixelBufferGetIOSurface(pb), NULL, NULL, NULL, NULL))
            transferErrors++;
        capture += now() - *start;
        st = VTCompressionSessionEncodeFrame(s, pb, CMTimeMake((int64_t)((*start - t0) * 1e6), 1000000),
                                             kCMTimeInvalid, NULL, start, NULL);
        CVPixelBufferRelease(pb);
        sent++;
        if (st) { printf("encode error %d\n", (int)st); break; }
    }
    VTCompressionSessionCompleteFrames(s, kCMTimeInvalid);
    double t = now() - t0;
    int n = atomic_load(&encoded);
    printf("RESULT %s%s %dx%d: %.1f fps (%d frames in %.2f s), capture %.1f ms, capture+encode %.1f ms, "
           "cpu %.0f%%, %.1f Mbit/s, failed %d (last %d), copy errors %d\n",
           useCA ? "ca" : "fb", live ? " live" : "", w, h, n / t, n, t, sent ? capture / sent * 1000 : 0,
           n ? latencySum / n * 1000 : 0, (cpu() - c0) / t * 100, atomic_load(&bytesOut) * 8 / t / 1e6,
           atomic_load(&failed), atomic_load(&lastError), transferErrors);
    VTCompressionSessionInvalidate(s);
    if (outFile) fclose(outFile);
    return n ? 0 : 3;
}

// --- buffers ------------------------------------------------------------------------------------
static int buffers(double secs) {
    if (!loadFunctions()) return 1;
    IOSurfaceRef s = screenSurface(), found[32];
    int n = 0;
    if (!s) return 1;
    uint32_t main = IOSurfaceGetID(s), seed[32], changes[32] = {0}, both = 0;
    printf("the one we are given: id %u\n", main);
    for (uint32_t id = 1; id < 20000 && n < 32; id++) {
        IOSurfaceRef c = IOSurfaceLookup(id);
        if (!c) continue;
        if (IOSurfaceGetWidth(c) == IOSurfaceGetWidth(s) && IOSurfaceGetHeight(c) == IOSurfaceGetHeight(s)) found[n++] = c;
        else CFRelease(c);
    }
    for (int i = 0; i < n; i++) seed[i] = IOSurfaceGetSeed(found[i]);
    double t0 = now(), last = t0, longest = 0;
    while (now() - t0 < secs) {
        for (int i = 0; i < n; i++) {
            uint32_t v = IOSurfaceGetSeed(found[i]);
            if (v == seed[i]) continue;
            seed[i] = v; changes[i]++; both++;
            if (now() - last > longest) longest = now() - last;
            last = now();
        }
        usleep(500);
    }
    for (int i = 0; i < n; i++) {
        uint32_t f = IOSurfaceGetPixelFormat(found[i]);
        printf("id %u format %c%c%c%c row %zu: %.1f changes a second\n", IOSurfaceGetID(found[i]), f >> 24, f >> 16 & 255,
               f >> 8 & 255, f & 255, IOSurfaceGetBytesPerRow(found[i]), changes[i] / secs);
    }
    printf("RESULT %d screen-sized buffers, %.1f changes a second together, longest gap %.0f ms\n", n, both / secs, longest * 1000);
    return 0;
}

// --- dot ----------------------------------------------------------------------------------------
@interface CAContext : NSObject
+ (instancetype)remoteContextWithOptions:(NSDictionary *)o;
@property (assign) CALayer *layer;
@property (assign) float level;
@property (readonly) unsigned contextId;
@end

static int dot(double secs) {
    Class C = NSClassFromString(@"CAContext");
    if (!C) { printf("no CAContext\n"); return 1; }
    NSMutableDictionary *opt = [NSMutableDictionary dictionary];
    // displayable: shown straight on the screen. ignoresHitTest: touches go through it to the app below.
    for (NSString *n in @[@"kCAContextDisplayable", @"kCAContextIgnoresHitTest", @"kCAContextSecure"]) {
        NSString **k = dlsym(RTLD_DEFAULT, n.UTF8String);
        if (k && *k) opt[*k] = @YES; else printf("missing %s\n", n.UTF8String);
    }
    if (opt.count < 2) return 1;
    CAContext *ctx = [C remoteContextWithOptions:opt];
    printf("dot context: %s id %u\n", ctx ? "made" : "refused", ctx ? ctx.contextId : 0);
    if (!ctx || !ctx.contextId) return 2;
    CALayer *root = [CALayer layer], *d = [CALayer layer];
    root.frame = CGRectMake(0, 0, 1536, 2048);
    CGFloat red[] = {1, 0.1, 0.1, 1}, white[] = {1, 1, 1, 1};
    CGColorSpaceRef rgb = CGColorSpaceCreateDeviceRGB();
    d.bounds = CGRectMake(0, 0, 60, 60);
    d.cornerRadius = 30;
    d.borderWidth = 6;
    d.backgroundColor = CGColorCreate(rgb, red);
    d.borderColor = CGColorCreate(rgb, white);
    d.position = CGPointMake(768, 1024);
    [root addSublayer:d];
    ctx.level = 10000010;
    ctx.layer = root;
    CABasicAnimation *a = [CABasicAnimation animationWithKeyPath:@"position"];
    a.fromValue = [NSValue value:&(CGPoint){300, 700} withObjCType:@encode(CGPoint)];
    a.toValue = [NSValue value:&(CGPoint){1236, 1348} withObjCType:@encode(CGPoint)];
    a.duration = 1;
    a.autoreverses = YES;
    a.repeatCount = HUGE_VALF;
    [d addAnimation:a forKey:@"move"];
    [CATransaction flush];
    CFRunLoopRunInMode(kCFRunLoopDefaultMode, secs, false);
    ctx.layer = nil;
    [CATransaction flush];
    printf("dot finished\n");
    return 0;
}

// --- surfaces: is the display's other buffer among those we can open? -------------------------------
static int surfaces(double secs) {
    if (!loadFunctions()) return 1;
    FBRef fb = NULL;
    FBGetMainDisplay(&fb);
    for (int layer = 0; layer < 6; layer++) {
        IOSurfaceRef s = NULL;
        int e = FBGetLayerDefaultSurface(fb, layer, &s);
        printf("layer %d: %#x id %u\n", layer, e, s ? IOSurfaceGetID(s) : 0);
    }
    enum { MAX = 400 };
    static IOSurfaceRef f[MAX]; static uint32_t seed[MAX]; static int changes[MAX];
    int n = 0;
    double t0 = now();
    for (uint32_t id = 1; id < 60000 && n < MAX; id++) if ((f[n] = IOSurfaceLookup(id))) { seed[n] = IOSurfaceGetSeed(f[n]); n++; }
    printf("%d surfaces, looked for %.1f s\n", n, now() - t0);
    t0 = now();
    while (now() - t0 < secs) {
        for (int i = 0; i < n; i++) { uint32_t v = IOSurfaceGetSeed(f[i]); if (v != seed[i]) { seed[i] = v; changes[i]++; } }
        usleep(2000);
    }
    for (int i = 0; i < n; i++) {
        uint32_t c = IOSurfaceGetPixelFormat(f[i]);
        if (changes[i] || IOSurfaceGetWidth(f[i]) * IOSurfaceGetHeight(f[i]) > 1000000)
            printf("id %u %zux%zu %#x planes %zu size %zu: %.1f changes a second\n", IOSurfaceGetID(f[i]), IOSurfaceGetWidth(f[i]),
                   IOSurfaceGetHeight(f[i]), c, IOSurfaceGetPlaneCount(f[i]), IOSurfaceGetAllocSize(f[i]), changes[i] / secs);
    }
    void *l = dlopen("/System/Library/PrivateFrameworks/IOMobileFramebuffer.framework/IOMobileFramebuffer", RTLD_NOW);
    for (const char **k = (const char *[]){"IOMobileFramebufferCopyLayerDisplayedSurface", "IOMobileFramebufferGetCurrentDefaultSurface",
         "IOMobileFramebufferSwapGetDisplayedSurface", "IOMobileFramebufferFrameInfo", "IOMobileFramebufferEnableFrameInfoNotifications",
         "IOMobileFramebufferSwapDirtyRegion", "IOMobileFramebufferGetSwapNotificationCenter", "IOMobileFramebufferCreateStatistics",
         "IOMobileFramebufferSwapSignal", "IOMobileFramebufferGetFrameBufferIDs", "IOMobileFramebufferSwapWaitWithTimeout", 0}; *k; k++)
        if (dlsym(l, *k)) printf("has %s\n", *k);
    return 0;
}

// --- counter: does the system tell us about every screen update, and does capturing slow them down? --
static int counter(double secs, BOOL capture) {
    if (!loadFunctions()) return 1;
    uint32_t (*frames)(mach_port_t) = sym("/System/Library/Frameworks/QuartzCore.framework/QuartzCore", "CARenderServerGetFrameCounter");
    IOSurfaceRef s = screenSurface();
    if (!frames || !s) return 1;
    size_t w = IOSurfaceGetWidth(s), h = IOSurfaceGetHeight(s);
    IOSurfaceRef full = IOSurfaceCreate((CFDictionaryRef)@{(id)kIOSurfaceWidth: @(w), (id)kIOSurfaceHeight: @(h),
        (id)kIOSurfaceBytesPerElement: @4, (id)kIOSurfaceBytesPerRow: @(w * 4), (id)kIOSurfaceAllocSize: @(w * 4 * h),
        (id)kIOSurfacePixelFormat: @(kCVPixelFormatType_32BGRA)});
    uint32_t first = frames(0), last = first, seed = IOSurfaceGetSeed(s), seeds = 0;
    int steps = 0, shots = 0;
    double t0 = now(), spent = 0, worst = 0, c0 = cpu();
    while (now() - t0 < secs) {
        uint32_t n = frames(0), v = IOSurfaceGetSeed(s);
        if (v != seed) { seed = v; seeds++; }
        if (n == last) { usleep(1000); continue; }
        last = n; steps++;
        if (!capture) continue;
        double a = now();
        CARender(0, CFSTR("LCD"), full, 0, 0);
        a = now() - a; spent += a; shots++;
        if (a > worst) worst = a;
    }
    double t = now() - t0;
    printf("RESULT counter went up %.1f a second in %.1f steps a second, buffer changed %.1f a second, captures %.1f a second "
           "(%.1f ms each, worst %.1f), cpu %.0f%%\n", (last - first) / t, steps / t, seeds / t, shots / t,
           shots ? spent / shots * 1000 : 0, worst * 1000, (cpu() - c0) / t * 100);
    return 0;
}

// --- clip: put the owner's clipboard back after a test --------------------------------------------
@interface NSObject (Pasteboard)
+ (id)generalPasteboard;
- (NSArray *)items;
- (NSArray *)pasteboardTypes;
- (NSData *)dataForPasteboardType:(NSString *)t;
- (void)setItems:(NSArray *)i;
@end
static int clip(BOOL save, NSString *file) {
    dlopen("/System/Library/Frameworks/UIKit.framework/UIKit", RTLD_NOW);
    id board = [NSClassFromString(@"UIPasteboard") generalPasteboard];
    if (!board) return 1;
    if (save) {
        NSMutableDictionary *d = [NSMutableDictionary dictionary];
        for (NSString *t in [board pasteboardTypes]) { NSData *v = [board dataForPasteboardType:t]; if (v) d[t] = v; }
        printf("saved %lu items' first, %lu kinds\n", (unsigned long)[[board items] count], (unsigned long)d.count);
        umask(077);
        return [d writeToFile:file atomically:YES] ? 0 : 1;
    }
    NSDictionary *d = [NSDictionary dictionaryWithContentsOfFile:file];
    if (!d) return 1;
    [board setItems:d.count ? @[d] : @[]];
    printf("put back %lu kinds\n", (unsigned long)d.count);
    return 0;
}

// --- fast: check or set Reduce Transparency & Reduce Motion (frees GPU blur & zoom overhead) -------
static int fastEffects(const char *arg) {
    setgid(501);
    setuid(501);
    void *h = dlopen("/usr/lib/libAccessibility.dylib", RTLD_NOW);
    uint8_t (*getC)(void) = h ? dlsym(h, "_AXSEnhanceBackgroundContrastEnabled") : NULL;
    void (*setC)(uint8_t) = h ? dlsym(h, "_AXSSetEnhanceBackgroundContrastEnabled") : NULL;
    uint8_t (*getM)(void) = h ? dlsym(h, "_AXSReduceMotionEnabled") : NULL;
    void (*setM)(uint8_t) = h ? dlsym(h, "_AXSSetReduceMotionEnabled") : NULL;
    if (!getC || !setC || !getM || !setM) { printf("missing Accessibility symbols\n"); return 1; }
    if (!strcmp(arg, "on") || !strcmp(arg, "off")) {
        uint8_t v = !strcmp(arg, "on");
        setC(v);
        setM(v);
        CFPreferencesAppSynchronize(CFSTR("com.apple.Accessibility"));
        usleep(200000);
    }
    printf("reduce_transparency=%d reduce_motion=%d\n", getC(), getM());
    return 0;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        setvbuf(stdout, NULL, _IONBF, 0);
        alarm(20); // whatever happens, never outlive this
        const char *m = argc > 1 ? argv[1] : "";
        if (!strcmp(m, "info")) {
            printf("uid %d\n", getuid());
            return loadFunctions() && screenSurface() ? 0 : 1;
        }
        if (!strcmp(m, "enc") && argc > 5)
            return encode(atoi(argv[2]), atoi(argv[3]), MIN(atof(argv[4]), 10), !strcmp(argv[5], "ca"), NO,
                          argc > 6 ? argv[6] : NULL);
        if (!strcmp(m, "live") && argc > 4)
            return encode(atoi(argv[2]), atoi(argv[3]), MIN(atof(argv[4]), 10), NO, YES, argc > 5 ? argv[5] : NULL);
        if (!strcmp(m, "clipsave") && argc > 2) return clip(YES, @(argv[2]));
        if (!strcmp(m, "cliprestore") && argc > 2) return clip(NO, @(argv[2]));
        if (!strcmp(m, "fast")) return fastEffects(argc > 2 ? argv[2] : "status");
        if (!strcmp(m, "counter") && argc > 3) return counter(MIN(atof(argv[2]), 10), atoi(argv[3]));
        if (!strcmp(m, "surfaces") && argc > 2) return surfaces(MIN(atof(argv[2]), 8));
        if (!strcmp(m, "buffers") && argc > 2) return buffers(MIN(atof(argv[2]), 10));
        if (!strcmp(m, "dot") && argc > 2) return dot(MIN(atof(argv[2]), 12));
        printf("see the top of probe.m for usage\n");
        return 64;
    }
}
