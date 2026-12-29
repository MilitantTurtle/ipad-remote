// The screen as H.264 video from the iPad's own encoder. A frame is sent only when the screen changes, and only while
// the PC keeps up: both in-flight frame count and in-flight byte volume are capped, so neither a slow network nor a
// sudden full-screen zoom animation can build up a delay.
//
// Each frame: "frame NUMBER KEY BYTES TIME READ\n", then that many bytes of H.264 with start codes. KEY is 1 if it can be
// decoded without earlier frames. TIME is when the screen was read, on the iPad's clock, and READ how
// long that took in milliseconds.
//
// HOW chooses how the screen is read:
//   0 (default): FigScreenCaptureController (MediaToolbox), Apple's hardware display-clone pipeline.
//   1:           always ask CARenderServerRenderDisplay to draw the screen again.
//   2:           mix CARenderServerRenderDisplay with copies of IOMobileFramebufferGetLayerDefaultSurface.
//   3:           only copy IOMobileFramebufferGetLayerDefaultSurface (zero second draw, 20-30 fps from the 1 buffer iOS exposes).
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <VideoToolbox/VideoToolbox.h>
#include <math.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <pthread.h>
#include <stdatomic.h>

#define SLOW_DRAW 0.017          // seconds; slower than this and fallback mode mixes in buffer copies
#define WAITING_FRAMES 4         // max unconfirmed frames in flight
#define MAX_ENCODING_FRAMES 2    // max frames inside the hardware encoder at once
#define MAX_INFLIGHT_BYTES 98304 // ~96 KB (~40 ms of Wi-Fi airtime), prevents zoom-animation bufferbloat

static atomic_int wantW, wantH, wantKbit, wantHow, askKey, broken, confirmed, encodedSeq, encodingNow;
static int sentNumber; // only touched under outLock inside onFrame

typedef struct { double time, read; } FrameInfo;

// --- Non-blocking stdout writer so VideoToolbox callbacks never stall on sshd/Wi-Fi pipes ----------
typedef struct OutPkt {
    struct OutPkt *next;
    size_t len;
    uint8_t data[];
} OutPkt;

static pthread_mutex_t outLock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t outCond = PTHREAD_COND_INITIALIZER;
static OutPkt *outHead, *outTail;
static int64_t totalEncodedBytes, cumEncodedBytes[256];

static void writeAll(const void *p, size_t n) {
    for (ssize_t k; n && ((k = write(1, p, n)) > 0 || errno == EINTR);)
        if (k > 0) { p = (const char *)p + k; n -= k; }
}
static void *senderThread(void *unused) {
    pthread_setname_np("video-out");
    for (;;) {
        pthread_mutex_lock(&outLock);
        while (!outHead) pthread_cond_wait(&outCond, &outLock);
        OutPkt *pkt = outHead;
        outHead = pkt->next;
        if (!outHead) outTail = NULL;
        pthread_mutex_unlock(&outLock);

        flockfile(stdout); // printf waits for this too, so text replies never land inside a frame
        fflush(stdout);
        writeAll(pkt->data, pkt->len);
        funlockfile(stdout);
        free(pkt);
    }
    return NULL;
}
static int64_t bytesInFlight(void) {
    int conf = atomic_load(&confirmed), enc = atomic_load(&encodedSeq);
    if (enc <= conf) return 0;
    if (enc - conf >= 250) return MAX_INFLIGHT_BYTES;
    int64_t b = cumEncodedBytes[enc & 255] - cumEncodedBytes[conf & 255];
    return b > 0 ? b : 0;
}

static void onFrame(void *ctx, void *frame, OSStatus st, VTEncodeInfoFlags flags, CMSampleBufferRef sb) {
    FrameInfo f = *(FrameInfo *)frame;
    free(frame);
    atomic_fetch_sub(&encodingNow, 1);
    if (st != noErr) { atomic_store(&broken, 1); return; }
    CMBlockBufferRef bb = sb ? CMSampleBufferGetDataBuffer(sb) : NULL;
    if (!bb) return; // rate-control frame drop, not an encoder failure
    CFArrayRef at = CMSampleBufferGetSampleAttachmentsArray(sb, false);
    BOOL key = !at || !CFArrayGetCount(at) ||
               !CFDictionaryContainsKey(CFArrayGetValueAtIndex(at, 0), kCMSampleAttachmentKey_NotSync);
    static const uint8_t start[4] = {0, 0, 0, 1};
    size_t len = CMBlockBufferGetDataLength(bb), psUsed = 0;
    uint8_t ps[1024];
    CMFormatDescriptionRef fd = CMSampleBufferGetFormatDescription(sb);
    for (size_t i = 0; key && i < 2; i++) {
        const uint8_t *p; size_t n;
        if (CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fd, i, &p, &n, NULL, NULL) || psUsed + n + 4 > sizeof ps) continue;
        memcpy(ps + psUsed, start, 4);
        memcpy(ps + psUsed + 4, p, n);
        psUsed += 4 + n;
    }
    size_t payloadLen = psUsed + len;

    pthread_mutex_lock(&outLock);
    int num = ++sentNumber;
    char head[96];
    int h = snprintf(head, sizeof head, "frame %d %d %zu %.4f %.1f\n", num, key, payloadLen, f.time, f.read * 1000);
    OutPkt *pkt = malloc(sizeof *pkt + h + payloadLen);
    if (!pkt) { sentNumber--; pthread_mutex_unlock(&outLock); atomic_store(&broken, 1); return; }
    pkt->next = NULL;
    pkt->len = h + payloadLen;
    memcpy(pkt->data, head, h);
    if (psUsed) memcpy(pkt->data + h, ps, psUsed);
    uint8_t *body = pkt->data + h + psUsed;
    if (CMBlockBufferCopyDataBytes(bb, 0, len, body)) {
        sentNumber--; free(pkt); pthread_mutex_unlock(&outLock); atomic_store(&broken, 1); return;
    }
    for (size_t o = 0; o + 4 <= len;) {
        size_t n = (size_t)body[o] << 24 | body[o + 1] << 16 | body[o + 2] << 8 | body[o + 3];
        if (n > len - o - 4) { sentNumber--; free(pkt); pthread_mutex_unlock(&outLock); atomic_store(&broken, 1); return; }
        memcpy(body + o, start, 4);
        o += 4 + n;
    }
    totalEncodedBytes += payloadLen;
    cumEncodedBytes[num & 255] = totalEncodedBytes;
    atomic_store(&encodedSeq, num);
    if (outTail) outTail->next = pkt; else outHead = pkt;
    outTail = pkt;
    pthread_cond_signal(&outCond);
    pthread_mutex_unlock(&outLock);
}

static int64_t encoderPtsStep;

static VTCompressionSessionRef makeEncoder(int w, int h, int kbit, CFDictionaryRef pixels) {
    VTCompressionSessionRef s = NULL;
    if (VTCompressionSessionCreate(NULL, w, h, kCMVideoCodecType_H264, NULL, pixels, NULL, onFrame, NULL, &s)) return NULL;
    encoderPtsStep = 0;
    VTSessionSetProperty(s, kVTCompressionPropertyKey_RealTime, kCFBooleanTrue);
    VTSessionSetProperty(s, kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse);
    VTSessionSetProperty(s, kVTCompressionPropertyKey_ProfileLevel, kVTProfileLevel_H264_Baseline_AutoLevel);
    VTSessionSetProperty(s, kVTCompressionPropertyKey_AverageBitRate, (CFNumberRef)@(kbit * 1000));
    // 1:1 1-second byte limit + fixed 1/60s synthetic PTS gives per-frame CBR behavior with 0 idle traffic.
    VTSessionSetProperty(s, kVTCompressionPropertyKey_DataRateLimits, (CFArrayRef)@[@(kbit * 125), @1]);
    VTSessionSetProperty(s, kVTCompressionPropertyKey_ExpectedFrameRate, (CFNumberRef)@60);
    VTSessionSetProperty(s, kVTCompressionPropertyKey_MaxKeyFrameInterval, (CFNumberRef)@100000);
    VTCompressionSessionPrepareToEncodeFrames(s);
    return s;
}

// --- Hardware display clone (FigScreenCaptureController) -------------------------------------------
@interface NSObject (IPadRemoteFigCap)
+ (id)screenCaptureControllerWithSize:(CGSize)sz minIntervalBetweenFrames:(CMTime)iv;
- (void)startCapture;
- (void)stopCapture;
@end

static pthread_mutex_t figLock = PTHREAD_MUTEX_INITIALIZER;
static id figCapturer;
static VTCompressionSessionRef figEncoder;
static CVPixelBufferRef figSavedPB; // private copy of a skipped frame; never holds FigScreenCaptureController's pool
static BOOL figHasSaved, figUnavailable, figEverWorked;
static double figChangedAt, figSavedTime, figSavedRead;
static int figFailCount;

static BOOL readyForNextFrameLocked(void) {
    int conf = atomic_load(&confirmed), enc = atomic_load(&encodedSeq), inEnc = atomic_load(&encodingNow);
    if (enc + inEnc - conf >= WAITING_FRAMES) return NO;
    if (inEnc >= MAX_ENCODING_FRAMES) return NO;
    if (bytesInFlight() >= MAX_INFLIGHT_BYTES) return NO;
    return YES;
}

static void saveSkippedFrameLocked(CVImageBufferRef src, double capT, double readDur) {
    size_t w = CVPixelBufferGetWidth(src), h = CVPixelBufferGetHeight(src);
    OSType fmt = CVPixelBufferGetPixelFormatType(src);
    if (!figSavedPB || CVPixelBufferGetWidth(figSavedPB) != w || CVPixelBufferGetHeight(figSavedPB) != h) {
        if (figSavedPB) { CVPixelBufferRelease(figSavedPB); figSavedPB = NULL; }
        NSDictionary *attr = @{(id)kCVPixelBufferIOSurfacePropertiesKey: @{}};
        if (CVPixelBufferCreate(NULL, w, h, fmt, (CFDictionaryRef)attr, &figSavedPB)) return;
    }
    if (CVPixelBufferLockBaseAddress(src, kCVPixelBufferLock_ReadOnly)) return;
    if (CVPixelBufferLockBaseAddress(figSavedPB, 0)) {
        CVPixelBufferUnlockBaseAddress(src, kCVPixelBufferLock_ReadOnly);
        return;
    }
    size_t planes = CVPixelBufferGetPlaneCount(src);
    if (planes) {
        for (size_t p = 0; p < planes; p++) {
            const uint8_t *sp = CVPixelBufferGetBaseAddressOfPlane(src, p);
            uint8_t *dp = CVPixelBufferGetBaseAddressOfPlane(figSavedPB, p);
            size_t sr = CVPixelBufferGetBytesPerRowOfPlane(src, p), dr = CVPixelBufferGetBytesPerRowOfPlane(figSavedPB, p);
            size_t ph = CVPixelBufferGetHeightOfPlane(src, p), row = sr < dr ? sr : dr;
            for (size_t y = 0; y < ph; y++) memcpy(dp + y * dr, sp + y * sr, row);
        }
    } else {
        const uint8_t *sp = CVPixelBufferGetBaseAddress(src);
        uint8_t *dp = CVPixelBufferGetBaseAddress(figSavedPB);
        size_t sr = CVPixelBufferGetBytesPerRow(src), dr = CVPixelBufferGetBytesPerRow(figSavedPB);
        size_t row = sr < dr ? sr : dr;
        for (size_t y = 0; y < h; y++) memcpy(dp + y * dr, sp + y * sr, row);
    }
    CVPixelBufferUnlockBaseAddress(figSavedPB, 0);
    CVPixelBufferUnlockBaseAddress(src, kCVPixelBufferLock_ReadOnly);
    figSavedTime = capT;
    figSavedRead = readDur;
    figHasSaved = YES;
}

static BOOL encodeLocked(VTCompressionSessionRef enc, CVImageBufferRef ib, double t, double readDur) {
    FrameInfo *f = malloc(sizeof *f);
    *f = (FrameInfo){t, readDur};
    atomic_fetch_add(&encodingNow, 1);
    NSDictionary *opt = atomic_exchange(&askKey, 0) ? @{(id)kVTEncodeFrameOptionKey_ForceKeyFrame: @YES} : nil;
    // Fixed 1/60s steps prevent idle screen pauses from draining the encoder's rate-control bucket.
    CMTime pts = CMTimeMake(++encoderPtsStep, 60), dur = CMTimeMake(1, 60);
    if (VTCompressionSessionEncodeFrame(enc, ib, pts, dur, (CFDictionaryRef)opt, f, NULL)) {
        atomic_fetch_sub(&encodingNow, 1);
        free(f);
        atomic_store(&broken, 1);
        return NO;
    }
    return YES;
}

@interface IPadRemoteCaptureDelegate : NSObject
@end
@implementation IPadRemoteCaptureDelegate
- (void)screenCaptureController:(id)c didReceiveSampleBuffer:(CMSampleBufferRef)sb transformFlags:(uint64_t)flags {
    CVImageBufferRef ib = sb ? CMSampleBufferGetImageBuffer(sb) : NULL;
    if (!ib) return;
    double t = now();
    double pts = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sb));
    double capT = (isfinite(pts) && pts > 0 && fabs(t - pts) < 1.0) ? pts : t;
    double readDur = t > capT ? t - capT : 0.0;
    pthread_mutex_lock(&figLock);
    if (c == figCapturer && figEncoder) {
        figChangedAt = t;
        figEverWorked = YES;
        figFailCount = 0;
        if (readyForNextFrameLocked()) {
            figHasSaved = NO;
            encodeLocked(figEncoder, ib, capT, readDur);
        } else {
            // Keep only the newest skipped frame in our own buffer so FigScreenCaptureController's pool stays free.
            saveSkippedFrameLocked(ib, capT, readDur);
        }
    }
    pthread_mutex_unlock(&figLock);
}
- (void)screenCaptureController:(id)c didFailWithStatus:(int)st {
    pthread_mutex_lock(&figLock);
    if (c == figCapturer) {
        if (!figEverWorked && ++figFailCount >= 5) figUnavailable = YES;
        else figFailCount++;
        atomic_store(&broken, 1);
    }
    pthread_mutex_unlock(&figLock);
}
- (void)screenCaptureControllerWasPreempted:(id)c {
    pthread_mutex_lock(&figLock);
    if (c == figCapturer) atomic_store(&broken, 1);
    pthread_mutex_unlock(&figLock);
}
- (void)screenCaptureControllerMediaServicesWereReset:(id)c {
    pthread_mutex_lock(&figLock);
    if (c == figCapturer) atomic_store(&broken, 1);
    pthread_mutex_unlock(&figLock);
}
@end

static Class figCaptureClass(void) {
    static Class cls;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        dlopen("/System/Library/Frameworks/MediaToolbox.framework/MediaToolbox", RTLD_NOW);
        cls = objc_getClass("FigScreenCaptureController");
    });
    return cls;
}

static void stopFigCapture(void) {
    id oldCap = nil;
    VTCompressionSessionRef oldEnc = NULL;
    pthread_mutex_lock(&figLock);
    oldCap = figCapturer; figCapturer = nil;
    oldEnc = figEncoder; figEncoder = NULL;
    figHasSaved = NO;
    if (figSavedPB) { CVPixelBufferRelease(figSavedPB); figSavedPB = NULL; }
    pthread_mutex_unlock(&figLock);
    if (oldCap) {
        [oldCap stopCapture];
        ((void (*)(id, SEL, id))objc_msgSend)(oldCap, sel_registerName("setDelegate:"), nil);
        [oldCap release];
    }
    if (oldEnc) {
        VTCompressionSessionInvalidate(oldEnc);
        CFRelease(oldEnc);
    }
}

static void resetInFlightCounters(void) {
    pthread_mutex_lock(&outLock);
    cumEncodedBytes[sentNumber & 255] = totalEncodedBytes;
    atomic_store(&encodedSeq, sentNumber);
    atomic_store(&confirmed, sentNumber);
    atomic_store(&encodingNow, 0);
    pthread_mutex_unlock(&outLock);
}

static void *videoThread(void *unused) {
    pthread_setname_np("video");
    pthread_t sender;
    pthread_create(&sender, NULL, senderThread, NULL);

    uint32_t (*frames)(mach_port_t) = dlsym(RTLD_DEFAULT, "CARenderServerGetFrameCounter");
    void (*render)(int, CFStringRef, IOSurfaceRef, int, int) = dlsym(RTLD_DEFAULT, "CARenderServerRenderDisplay");
    void *lib = dlopen("/System/Library/PrivateFrameworks/IOSurfaceAccelerator.framework/IOSurfaceAccelerator", RTLD_NOW);
    int (*accelCreate)(CFAllocatorRef, int, void **) = lib ? dlsym(lib, "IOSurfaceAcceleratorCreate") : NULL;
    unsigned (*accelCopy)(void *, IOSurfaceRef, IOSurfaceRef, void *, void *, void *, void *) =
        lib ? dlsym(lib, "IOSurfaceAcceleratorTransferSurface") : NULL;
    void *accel = NULL;
    if (accelCreate) accelCreate(NULL, 0, &accel);
    void *fbLib = dlopen("/System/Library/PrivateFrameworks/IOMobileFramebuffer.framework/IOMobileFramebuffer", RTLD_NOW);
    int (*mainDisplay)(void **) = fbLib ? dlsym(fbLib, "IOMobileFramebufferGetMainDisplay") : NULL;
    int (*displaySurface)(void *, int, IOSurfaceRef *) = fbLib ? dlsym(fbLib, "IOMobileFramebufferGetLayerDefaultSurface") : NULL;
    void *display = NULL;
    IOSurfaceRef shown = NULL;
    if (mainDisplay && displaySurface && !mainDisplay(&display)) displaySurface(display, 0, &shown);
    if (shown && (IOSurfaceGetWidth(shown) != W || IOSurfaceGetHeight(shown) != H)) shown = NULL;
    if (!frames || !render || !accel || !accelCopy) { printf("novideo missing system functions\n"); return NULL; }

    IPadRemoteCaptureDelegate *delegate = [IPadRemoteCaptureDelegate new];
    VTCompressionSessionRef encoder = NULL;
    CVPixelBufferPoolRef pool = NULL;
    IOSurfaceRef full = NULL;
    int w = 0, h = 0, kbit = 0, how = -1, extra = 0, failures = 0;
    BOOL usingFig = NO, due = NO;
    uint32_t seen = 0, shownSeen = 0;
    double extraAt = 0, changedAt = 0, drawTime = 0, mixUntil = 0, sentAt = 0;

    for (;;) @autoreleasepool {
        int nw = atomic_load(&wantW), nh = atomic_load(&wantH), nk = atomic_load(&wantKbit), nhow = atomic_load(&wantHow);
        if (nw != w || nh != h || nk != kbit || nhow != how || atomic_exchange(&broken, 0)) {
            stopFigCapture();
            if (encoder) { VTCompressionSessionInvalidate(encoder); CFRelease(encoder); encoder = NULL; }
            if (pool) { CVPixelBufferPoolRelease(pool); pool = NULL; }
            w = nw; h = nh; kbit = nk; how = nhow; usingFig = NO;
            if (w) {
                if (figFailCount > 0) usleep(250000);
                Class figCls = (how == 0 && !figUnavailable) ? figCaptureClass() : Nil;
                if (figCls) {
                    VTCompressionSessionRef s = makeEncoder(w, h, kbit, NULL);
                    id cap = s ? [[figCls screenCaptureControllerWithSize:CGSizeMake(w, h)
                                                 minIntervalBetweenFrames:CMTimeMake(1, 60)] retain] : nil;
                    if (s && cap) {
                        pthread_mutex_lock(&figLock);
                        figEncoder = s;
                        figCapturer = cap;
                        figChangedAt = now();
                        resetInFlightCounters();
                        atomic_store(&askKey, 1);
                        pthread_mutex_unlock(&figLock);
                        ((void (*)(id, SEL, id))objc_msgSend)(cap, sel_registerName("setDelegate:"), delegate);
                        [cap startCapture];
                        usingFig = YES;
                        failures = 0;
                    } else {
                        if (cap) [cap release];
                        if (s) { VTCompressionSessionInvalidate(s); CFRelease(s); }
                        figUnavailable = YES;
                    }
                }
                if (!usingFig) {
                    NSDictionary *want = @{(id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_32BGRA),
                        (id)kCVPixelBufferWidthKey: @(w), (id)kCVPixelBufferHeightKey: @(h),
                        (id)kCVPixelBufferIOSurfacePropertiesKey: @{}};
                    CVPixelBufferPoolCreate(NULL, NULL, (CFDictionaryRef)want, &pool);
                    encoder = makeEncoder(w, h, kbit, (CFDictionaryRef)want);
                    if (!encoder || !pool) {
                        if (failures++ == 5) { printf("novideo the encoder would not start\n"); return NULL; }
                        atomic_store(&broken, 1);
                        usleep(300000);
                        continue;
                    }
                    pthread_mutex_lock(&figLock);
                    resetInFlightCounters();
                    atomic_store(&askKey, 1);
                    pthread_mutex_unlock(&figLock);
                }
            }
        }
        if (!w) { usleep(30000); continue; }

        if (usingFig) {
            pthread_mutex_lock(&figLock);
            BOOL sentSaved = NO;
            if (figHasSaved && figSavedPB && figEncoder && readyForNextFrameLocked()) {
                figHasSaved = NO;
                encodeLocked(figEncoder, figSavedPB, figSavedTime, figSavedRead);
                sentSaved = YES;
            }
            BOOL hasSaved = figHasSaved;
            double idle = now() - figChangedAt;
            BOOL needFreshKey = atomic_load(&askKey) && atomic_load(&encodedSeq) > 0 && idle > 0.25 && !hasSaved;
            pthread_mutex_unlock(&figLock);
            if (needFreshKey) { atomic_store(&broken, 1); continue; }
            usleep(hasSaved || sentSaved ? 2000 : (idle < 1.0 ? 5000 : 20000));
            continue;
        }

        if (!readyForNextFrameLocked()) { usleep(1000); continue; }

        double t = now();
        uint32_t n = frames(0);
        BOOL send = atomic_load(&askKey), copy = NO;
        if (how == 3 && shown) {
            uint32_t v = IOSurfaceGetSeed(shown);
            if (v != shownSeen) { shownSeen = v; changedAt = t; send = copy = YES; }
            else if (send) copy = YES;
        } else {
            BOOL mixed = shown && (how == 2 || (how == 0 && t < mixUntil));
            if (n != seen) { seen = n; extra = 4; extraAt = t + 0.1; changedAt = t; due = YES; }
            uint32_t v = shown ? IOSurfaceGetSeed(shown) : 0;
            if (!send && mixed && v != shownSeen) send = copy = YES;
            else if (due && (!mixed || t - sentAt > 0.031)) send = YES;
            shownSeen = v;
            if (!send && extra && t >= extraAt) { extra--; extraAt = t + 0.1; send = YES; }
        }
        if (!send) { usleep(t - changedAt < 1 ? 2000 : 8000); continue; }

        CVPixelBufferRef pb = NULL;
        if (CVPixelBufferPoolCreatePixelBuffer(NULL, pool, &pb)) { usleep(5000); continue; }
        IOSurfaceRef target = CVPixelBufferGetIOSurface(pb);
        double drawn = now();
        sentAt = t; due = NO;
        if (copy) accelCopy(accel, shown, target, NULL, NULL, NULL, NULL);
        else if (w == W && h == H) render(0, CFSTR("LCD"), target, 0, 0);
        else {
            if (!full) full = IOSurfaceCreate((CFDictionaryRef)@{(id)kIOSurfaceWidth: @W, (id)kIOSurfaceHeight: @H,
                (id)kIOSurfaceBytesPerElement: @4, (id)kIOSurfaceBytesPerRow: @(W * 4),
                (id)kIOSurfaceAllocSize: @(W * H * 4), (id)kIOSurfacePixelFormat: @(kCVPixelFormatType_32BGRA)});
            render(0, CFSTR("LCD"), full, 0, 0);
            accelCopy(accel, full, target, NULL, NULL, NULL, NULL);
        }
        double took = now() - drawn;
        if (!copy && t - changedAt < 0.05) {
            drawTime += (took - drawTime) * 0.3;
            if (drawTime > SLOW_DRAW) { mixUntil = t + 1; drawTime = SLOW_DRAW * 0.7; }
        }
        if (encodeLocked(encoder, pb, t, took)) failures = 0;
        CVPixelBufferRelease(pb);
    }
}
// Width 0 stops it. Sizes are for the upright (portrait) screen.
static void video(int w, int h, int kbit, int how) {
    static BOOL started;
    if (w < 0 || w > W || h < 0 || h > H || (w && (w < 64 || h < 64 || kbit < 100 || kbit > 100000))) return;
    atomic_store(&wantH, h);
    atomic_store(&wantKbit, kbit);
    atomic_store(&wantHow, how);
    atomic_store(&wantW, w);
    if (w) atomic_store(&askKey, 1);
    pthread_t t;
    if (w && !started) started = !pthread_create(&t, NULL, videoThread, NULL);
}
