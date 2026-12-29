// iPad side of the hotkey: draws a mouse pointer above every app and turns commands into touches and key presses.
// Started over SSH by the PC app and talks only through that connection: no network port, nothing left running.
//
// Commands, one per line on standard input (distances are screen pixels as the user sees them):
//   show | hide          pointer on or off (hide also lets go of everything)
//   m DX DY              move          b 1 | b 0     finger down | up at the pointer
//   w DX DY              scroll        k USAGE 1|0   key down | up (USB keyboard usage number)
//   c USAGE CODEPOINT    press whatever iPad key combination types this Unicode character (lifted by "k USAGE 0")
//   home 1|0             Home button   back          tap the app's back arrow
//   t X Y 1|0            finger at a place on the upright screen, in pixels; 0 lifts it, or just moves the pointer there
//   release              let go of every key and touch
//   video W H KBIT [HOW] send the screen as video (see video.h); "video 0 0 0" stops
//   got N                video frame N has arrived    key   start again with a complete picture
//   time                 answers "time SECONDS", the iPad's clock
//   share 1|0            report text copied on the iPad while the pointer is showing
//   clip BASE64          put this text on the iPad's clipboard (send it just before the Cmd+V keys)
//   p                    answers "pong"
// Any line may start with "@MS ", the PC's clock in milliseconds when the hand moved: iOS works out how fast a finger is
// going from these times, and arrival times over Wi-Fi are too uneven for that.
// Answers: "ready ANGLE", "angle ANGLE" when the iPad is turned, "pong", "noback", "clip BASE64" when text is copied on
// the iPad, or just "clip" when something else is (a picture, or more text than CLIP_LIMIT).
// ANGLE is how far the viewer must turn the portrait picture: 0, 90, 180 or 270.
#import <Foundation/Foundation.h>
#import <IOSurface/IOSurfaceRef.h>
#import <QuartzCore/QuartzCore.h>
#include <dlfcn.h>
#include <errno.h>
#include <mach/mach_time.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <signal.h>
#include <unistd.h>
#include "back.h"

#define W 1536
#define H 2048
#define CLIP_LIMIT 500000 // bytes of text
#define QUIET_LIMIT 4.0 // seconds without a word from the PC before letting go; three times that, exit

// --- private system functions ---------------------------------------------------------------------
@interface CAContext : NSObject
+ (instancetype)remoteContextWithOptions:(NSDictionary *)o;
@property (assign) CALayer *layer;
@property (assign) float level;
@property (readonly) unsigned contextId;
@end
@interface FBSOrientationUpdate : NSObject
- (long long)orientation;
@end
@interface FBSOrientationObserver : NSObject
- (long long)activeInterfaceOrientation;
- (void)setHandler:(void (^)(FBSOrientationUpdate *))h;
@end

typedef CFTypeRef HIDEvent, HIDClient;
static HIDClient (*ClientCreate)(CFAllocatorRef);
static void (*ClientDispatch)(HIDClient, HIDEvent);
static HIDEvent (*MakeKey)(CFAllocatorRef, uint64_t, uint32_t page, uint32_t usage, Boolean down, uint32_t);
static HIDEvent (*MakeUnicode)(CFAllocatorRef, uint64_t, const uint8_t *utf8, CFIndex len, uint32_t enc, uint32_t opt);
static HIDEvent (*MakeHand)(CFAllocatorRef, uint64_t, uint32_t type, uint32_t index, uint32_t identity, uint32_t mask,
                            uint32_t buttons, double x, double y, double z, double tip, double barrel,
                            Boolean range, Boolean touch, uint32_t);
static HIDEvent (*MakeFinger)(CFAllocatorRef, uint64_t, uint32_t index, uint32_t identity, uint32_t mask, double x,
                              double y, double z, double tip, double twist, Boolean range, Boolean touch, uint32_t);
static void (*Append)(HIDEvent, HIDEvent);
static void (*SetInt)(HIDEvent, uint32_t field, int);
static void (*SetSender)(HIDEvent, uint64_t);
static HIDClient hid;

static BOOL loadInput(void) {
    void *l = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_NOW);
#define GET(v, n) if (!(v = dlsym(l, n))) { printf("error missing %s\n", n); return NO; }
    GET(ClientCreate, "IOHIDEventSystemClientCreate")
    GET(ClientDispatch, "IOHIDEventSystemClientDispatchEvent")
    GET(MakeKey, "IOHIDEventCreateKeyboardEvent")
    MakeUnicode = dlsym(l, "IOHIDEventCreateUnicodeEvent");
    GET(MakeHand, "IOHIDEventCreateDigitizerEvent")
    GET(MakeFinger, "IOHIDEventCreateDigitizerFingerEvent")
    GET(Append, "IOHIDEventAppendEvent")
    GET(SetInt, "IOHIDEventSetIntegerValue")
    GET(SetSender, "IOHIDEventSetSenderID")
    return (hid = ClientCreate(NULL)) != NULL;
}
static void dispatchEvent(HIDEvent e) {
    SetSender(e, 0x8000000817319372); // the sender number iOS accepts touches from
    ClientDispatch(hid, e);
    CFRelease(e);
}

// --- keys and touch -------------------------------------------------------------------------------
static BOOL held[256], homeHeld, down;
static double px = W / 2, py = H / 2; // pointer, in portrait pixels
static double fx, fy;                 // finger, in portrait pixels

// When the PC says this happened, on the iPad's clock. The quickest message so far shows how far apart the clocks are.
static double pcTime, clockGap = 1e18; // pcTime: 0 if the line had no time
static uint64_t eventTime(void) {
    static uint64_t last;
    uint64_t t = mach_absolute_time();
    if (pcTime) {
        double n = CACurrentMediaTime();
        clockGap = MIN(clockGap + 1e-5, n - pcTime); // the small step follows clocks that drift
        double age = n - pcTime - clockGap;
        if (age > 0.5) { clockGap = n - pcTime; age = 0; }
        static mach_timebase_info_data_t tb;
        if (!tb.denom) mach_timebase_info(&tb);
        t -= (uint64_t)(age * 1e9 * tb.denom / tb.numer);
    }
    if (t <= last) t = last + 1;
    return last = t;
}

static void sendKey(uint32_t page, uint32_t usage, BOOL on) {
    dispatchEvent(MakeKey(NULL, mach_absolute_time(), page, usage, on, 0));
}

// --- Hardware keyboard layout reverse-map (types whatever character the PC keyboard produced) -----
typedef struct { uint8_t usage, shift, opt; } KeyStroke;
#define KEYMAP_MAX 0x3000
static KeyStroke keyMap[KEYMAP_MAX];
static BOOL keyMapBuilt;
static uint8_t slotUsage[256], slotModFix[256]; // per PC usage: mapped iPad usage and temporary Shift/Opt override bits

static void buildKeyMap(void) {
    keyMapBuilt = YES;
    dlopen("/System/Library/Frameworks/UIKit.framework/UIKit", RTLD_NOW);
    void *gs = dlopen("/System/Library/PrivateFrameworks/GraphicsServices.framework/GraphicsServices", RTLD_NOW);
    if (!gs) return;
    void (*gsInit)(void) = dlsym(gs, "GSInitialize");
    void *(*kbCreate)(CFStringRef, uint32_t) = dlsym(gs, "GSKeyboardCreate");
    void (*kbRelease)(void *) = dlsym(gs, "GSKeyboardRelease");
    uint32_t (*hwType)(void) = dlsym(gs, "GSKeyboardGetHWKeyboardType");
    if (!kbCreate) return;
    if (gsInit) gsInit();

    NSDictionary *gp = [NSDictionary dictionaryWithContentsOfFile:@"/var/mobile/Library/Preferences/.GlobalPreferences.plist"];
    NSArray *kbs = gp[@"AppleKeyboards"] ?: gp[@"ApplePasscodeKeyboards"];
    NSString *first = [kbs isKindOfClass:[NSArray class]] && kbs.count ? kbs.firstObject : @"en_US";
    NSString *hw = nil;
    Class ctlCls = objc_getClass("UIKeyboardInputModeController");
    if (ctlCls) {
        id ctl = ((id (*)(id, SEL))objc_msgSend)((id)ctlCls, sel_registerName("sharedInputModeController"));
        id im = ctl ? ((id (*)(id, SEL, id))objc_msgSend)(ctl, sel_registerName("inputModeWithIdentifier:"), first) : nil;
        if (im && [ctl respondsToSelector:sel_registerName("hardwareLayoutToUseForInputMode:")])
            hw = ((id (*)(id, SEL, id))objc_msgSend)(ctl, sel_registerName("hardwareLayoutToUseForInputMode:"), im);
        if ((!hw || [hw isEqualToString:@"Automatic"]) && im && [im respondsToSelector:sel_registerName("automaticHardwareLayout")])
            hw = ((id (*)(id, SEL))objc_msgSend)(im, sel_registerName("automaticHardwareLayout"));
    }
    if (!hw || !hw.length || [hw isEqualToString:@"Automatic"]) hw = @"US";

    void *kb = kbCreate((CFStringRef)hw, hwType ? hwType() : 0);
    if (!kb) kb = kbCreate(CFSTR("US"), 0);
    if (!kb) return;

    Class evCls = objc_getClass("UIPhysicalKeyboardEvent");
    SEL mkSel = sel_registerName("_eventWithInput:inputFlags:");
    SEL setSel = sel_registerName("_setHIDEvent:keyboard:");
    SEL outSel = sel_registerName("_modifiedInput");
    id ev = (evCls && [evCls respondsToSelector:mkSel])
                ? ((id (*)(id, SEL, id, int))objc_msgSend)((id)evCls, mkSel, @"", 0)
                : nil;
    if (ev && [ev respondsToSelector:setSel] && [ev respondsToSelector:outSel]) {
        const struct { uint8_t s, o; } combos[4] = {{0, 0}, {1, 0}, {0, 1}, {1, 1}};
        for (int c = 0; c < 4; c++) {
            HIDEvent hs = MakeKey(NULL, 0, 7, 225, combos[c].s, 0);
            ((void (*)(id, SEL, HIDEvent, void *))objc_msgSend)(ev, setSel, hs, kb);
            CFRelease(hs);
            HIDEvent ho = MakeKey(NULL, 0, 7, 226, combos[c].o, 0);
            ((void (*)(id, SEL, HIDEvent, void *))objc_msgSend)(ev, setSel, ho, kb);
            CFRelease(ho);
            for (int u = 4; u <= 100; u++) {
                if (u > 56 && u < 100) continue;
                HIDEvent dn = MakeKey(NULL, 0, 7, (uint32_t)u, 1, 0);
                ((void (*)(id, SEL, HIDEvent, void *))objc_msgSend)(ev, setSel, dn, kb);
                NSString *str = ((id (*)(id, SEL))objc_msgSend)(ev, outSel);
                CFRelease(dn);
                HIDEvent up = MakeKey(NULL, 0, 7, (uint32_t)u, 0, 0);
                ((void (*)(id, SEL, HIDEvent, void *))objc_msgSend)(ev, setSel, up, kb);
                CFRelease(up);
                if (str.length == 1) {
                    unichar ch = [str characterAtIndex:0];
                    if (ch >= 32 && ch < KEYMAP_MAX && !keyMap[ch].usage)
                        keyMap[ch] = (KeyStroke){(uint8_t)u, combos[c].s, combos[c].o};
                }
            }
        }
    }
    if (kbRelease) kbRelease(kb); else CFRelease(kb);
}

static void key(int usage, BOOL on) {
    if (usage < 4 || usage > 255) return;
    if (!on && slotUsage[usage]) {
        uint8_t u = slotUsage[usage], fix = slotModFix[usage];
        slotUsage[usage] = 0;
        slotModFix[usage] = 0;
        sendKey(7, u, NO);
        if (fix & 1) {
            sendKey(7, 225, held[225]);
            if (held[229]) sendKey(7, 229, YES);
        }
        if (fix & 2) {
            sendKey(7, 226, held[226]);
            if (held[230]) sendKey(7, 230, YES);
        }
        return;
    }
    if (!on && !held[usage]) return;
    held[usage] = on;
    sendKey(7, usage, on);
}

static void charKey(int slot, int cp) {
    if (slot < 4 || slot > 223 || cp <= 32 || slotUsage[slot] || held[slot]) return;
    if (!keyMapBuilt) buildKeyMap();
    KeyStroke ks = cp < KEYMAP_MAX ? keyMap[cp] : (KeyStroke){0, 0, 0};
    if (!ks.usage) {
        if (MakeUnicode) {
            NSString *s = [[[NSString alloc] initWithBytes:&cp length:sizeof cp encoding:NSUTF32LittleEndianStringEncoding] autorelease];
            const char *u8 = s.UTF8String;
            if (u8 && *u8) {
                HIDEvent e = MakeUnicode(NULL, mach_absolute_time(), (const uint8_t *)u8, (CFIndex)strlen(u8), 0, 0);
                if (e) { dispatchEvent(e); return; }
            }
        }
        key(slot, YES);
        return;
    }
    BOOL physShift = held[225] || held[229], physOpt = held[226] || held[230];
    uint8_t fix = 0;
    if ((BOOL)ks.shift != physShift) {
        fix |= 1;
        if (ks.shift) sendKey(7, 225, YES);
        else { if (held[225]) sendKey(7, 225, NO); if (held[229]) sendKey(7, 229, NO); }
    }
    if ((BOOL)ks.opt != physOpt) {
        fix |= 2;
        if (ks.opt) sendKey(7, 226, YES);
        else { if (held[226]) sendKey(7, 226, NO); if (held[230]) sendKey(7, 230, NO); }
    }
    slotUsage[slot] = ks.usage;
    slotModFix[slot] = fix;
    sendKey(7, ks.usage, YES);
}
static void home(BOOL on) {
    if (homeHeld == on) return;
    homeHeld = on;
    sendKey(0x0c, 0x40, on);
}
static void finger(BOOL on, double x, double y) {
    enum { Range = 1, Touch = 2, Position = 4, Identity = 32 };
    if (!on && !down) return;
    BOOL edge = on != down;
    uint32_t hm = edge ? Range | Touch | Identity : Position, fm = edge ? Range | Touch : Position;
    if (edge && !on) hm |= Position;
    down = on; fx = x; fy = y;
    uint64_t t = eventTime();
    HIDEvent hand = MakeHand(NULL, t, 3, 1 << 22, 1, hm, 0, x / W, y / H, 0, 0, 0, 0, 0, 0);
    SetInt(hand, 4, 1);           // built in
    SetInt(hand, 11 << 16 | 25, 1); // part of the display
    HIDEvent f = MakeFinger(NULL, t, 3, 2, fm, x / W, y / H, 0, 0, 0, on, on, 0);
    Append(hand, f);
    CFRelease(f);
    dispatchEvent(hand);
}

// --- which way up ---------------------------------------------------------------------------------
static int angle = 0;
static FBSOrientationObserver *observer;
static int angleFor(long long o) { return o == 2 ? 180 : o == 3 ? 270 : o == 4 ? 90 : 0; }
// A movement as the user sees it, turned into portrait pixels.
static void toPortrait(double dx, double dy, double *x, double *y) {
    switch (angle) {
        case 90: *x = dy; *y = -dx; break;
        case 180: *x = -dx; *y = -dy; break;
        case 270: *x = -dy; *y = dx; break;
        default: *x = dx; *y = dy;
    }
}

// --- pointer --------------------------------------------------------------------------------------
static CAContext *context;
static CALayer *root;
static CAShapeLayer *arrow;
static double clampTo(double v, double hi) { return v < 1 ? 1 : v > hi - 2 ? hi - 2 : v; }

static void draw(void) {
    if (root.hidden) return;
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    arrow.position = CGPointMake(px, py);
    arrow.affineTransform = CGAffineTransformMakeRotation(-angle * M_PI / 180);
    [CATransaction commit];
    [CATransaction flush];
}
static BOOL makePointer(void) {
    NSMutableDictionary *opt = [NSMutableDictionary dictionary];
    // Straight on the screen, above apps, and touches pass through it.
    for (NSString *n in @[@"kCAContextDisplayable", @"kCAContextIgnoresHitTest", @"kCAContextSecure"]) {
        NSString **k = dlsym(RTLD_DEFAULT, n.UTF8String);
        if (k && *k) opt[*k] = @YES;
    }
    context = [[NSClassFromString(@"CAContext") remoteContextWithOptions:opt] retain];
    if (opt.count < 3 || !context.contextId) return NO;
    root = [[CALayer layer] retain];
    root.frame = CGRectMake(0, 0, W, H);
    root.hidden = YES;
    // The usual arrow, tip at 0,0.
    static const CGPoint p[] = {{0, 0}, {0, 58}, {13, 46}, {22, 67}, {31, 63}, {22, 43}, {40, 43}};
    CGMutablePathRef path = CGPathCreateMutable();
    CGPathAddLines(path, NULL, p, 7);
    CGPathCloseSubpath(path);
    CGColorSpaceRef rgb = CGColorSpaceCreateDeviceRGB();
    arrow = [[CAShapeLayer layer] retain];
    arrow.anchorPoint = CGPointZero;
    arrow.path = path;
    arrow.fillColor = CGColorCreate(rgb, (CGFloat[]){0, 0, 0, 1});
    arrow.strokeColor = CGColorCreate(rgb, (CGFloat[]){1, 1, 1, 1});
    arrow.lineWidth = 4;
    arrow.lineJoin = kCALineJoinRound;
    [root addSublayer:arrow];
    context.level = 10000010;
    context.layer = root;
    draw();
    return YES;
}
static void show(BOOL on) {
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    if (on) {
        arrow.position = CGPointMake(px, py);
        arrow.affineTransform = CGAffineTransformMakeRotation(-angle * M_PI / 180);
    }
    root.hidden = !on;
    [CATransaction commit];
    [CATransaction flush];
}

// --- VSync-paced wheel & drag (turns bunched Wi-Fi packets into smooth 60 Hz iPad touches) --------
static BOOL wheeling, dragging, busy;
static double wx, wy, lastWheelAt;
static double dragX, dragY, dragVX, dragVY, dragAt, dragPcAt, lastFingerAt;
static int vsyncTicks;

static void fingerNow(BOOL on, double x, double y) {
    pcTime = 0;
    lastFingerAt = CACurrentMediaTime();
    finger(on, x, y);
}
static void endWheel(void) {
    wx = wy = 0;
    if (!wheeling) return;
    wheeling = NO;
    fingerNow(NO, fx, fy);
}
static void stepWheel(void) {
    double rem = hypot(wx, wy);
    if (rem < 1.5) {
        if (wheeling && CACurrentMediaTime() - lastWheelAt >= 0.065) endWheel();
        return;
    }
    if (!wheeling) { fingerNow(YES, px, py); wheeling = YES; }
    double frac = rem > 180 ? 0.45 : 0.35;
    double sx = wx * frac, sy = wy * frac;
    double nx = fx + sx, ny = fy + sy;
    if (nx < 50 || nx > W - 50 || ny < 50 || ny > H - 50) {
        fingerNow(NO, fx, fy);
        wheeling = NO;
        return; // next 60 Hz tick starts again from the pointer
    }
    wx -= sx; wy -= sy;
    fingerNow(YES, nx, ny);
}
static void wheel(double dx, double dy) {
    if (down && !wheeling) return; // the button is held: leave the drag alone
    double x, y;
    toPortrait(dx, dy, &x, &y);
    wx += x; wy += y;
    lastWheelAt = CACurrentMediaTime();
}

static void startDrag(double x, double y) {
    dragging = YES;
    dragX = x; dragY = y;
    dragVX = dragVY = 0;
    dragAt = CACurrentMediaTime();
    dragPcAt = pcTime;
    fingerNow(YES, x, y);
}
static void moveDrag(double x, double y) {
    if (!down) { startDrag(x, y); return; }
    dragging = YES;
    double t = CACurrentMediaTime();
    double dt = (pcTime && dragPcAt && pcTime > dragPcAt) ? (pcTime - dragPcAt) : (t - dragAt);
    if (dt > 0.002 && dt < 0.2) {
        double vx = (x - dragX) / dt, vy = (y - dragY) / dt;
        dragVX = dragVX * 0.35 + vx * 0.65;
        dragVY = dragVY * 0.35 + vy * 0.65;
    } else if (dt >= 0.2) {
        dragVX = dragVY = 0;
    }
    dragX = x; dragY = y;
    dragAt = t;
    dragPcAt = pcTime;
}
static void endDrag(double x, double y) {
    dragging = NO;
    dragVX = dragVY = 0;
    if (!down) return;
    if (CACurrentMediaTime() - lastFingerAt >= 0.005 && hypot(x - fx, y - fy) > 0.5) fingerNow(YES, x, y);
    fingerNow(NO, fx, fy);
}
static void stepDrag(void) {
    if (!down || !dragging || wheeling || busy) return;
    double age = CACurrentMediaTime() - dragAt;
    double lead = age < 0.022 ? MIN(age, 0.016) : 0.0;
    double tx = clampTo(dragX + dragVX * lead, W);
    double ty = clampTo(dragY + dragVY * lead, H);
    if (hypot(tx - fx, ty - fy) < 0.4) {
        if (age > 0.05) dragVX = dragVY = 0;
        return;
    }
    double nx = fx + (tx - fx) * 0.75;
    double ny = fy + (ty - fy) * 0.75;
    fingerNow(YES, nx, ny);
}

@interface IPadRemoteVSync : NSObject
@end
@implementation IPadRemoteVSync
- (void)tick:(CADisplayLink *)dl {
    vsyncTicks++;
    stepWheel();
    stepDrag();
}
@end

static void startVSyncPacer(void) {
    IPadRemoteVSync *target = [IPadRemoteVSync new];
    CADisplayLink *dl = [[CADisplayLink displayLinkWithTarget:target selector:@selector(tick:)] retain];
    [dl addToRunLoop:[NSRunLoop mainRunLoop] forMode:NSRunLoopCommonModes];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 80 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
        if (vsyncTicks > 0) return;
        dispatch_source_t t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
        dispatch_source_set_timer(t, DISPATCH_TIME_NOW, 16667 * NSEC_PER_USEC, 1500 * NSEC_PER_USEC);
        dispatch_source_set_event_handler(t, ^{ stepWheel(); stepDrag(); });
        dispatch_resume(t);
    });
}

// --- Back: iOS has no Back button, so find the app's arrow in the title bar and tap it -------------
// Asks the system to draw the screen for us. Reading the display's own surface is quicker, but there are two that
// take turns, so it can be one change out of date.
static uint32_t *screenCopy(void) {
    static void (*render)(int, CFStringRef, IOSurfaceRef, int, int);
    static IOSurfaceRef copy;
    if (!render) render = dlsym(RTLD_DEFAULT, "CARenderServerRenderDisplay");
    if (!copy) copy = IOSurfaceCreate((CFDictionaryRef)@{(id)kIOSurfaceWidth: @W, (id)kIOSurfaceHeight: @H,
        (id)kIOSurfaceBytesPerElement: @4, (id)kIOSurfaceBytesPerRow: @(W * 4),
        (id)kIOSurfaceAllocSize: @(W * H * 4), (id)kIOSurfacePixelFormat: @((unsigned)'BGRA')});
    uint32_t *out = render && copy ? malloc(W * H * 4) : NULL;
    if (!out) return NULL;
    render(0, CFSTR("LCD"), copy, 0, 0);
    IOSurfaceLock(copy, kIOSurfaceLockReadOnly, NULL);
    memcpy(out, IOSurfaceGetBaseAddress(copy), W * H * 4);
    IOSurfaceUnlock(copy, kIOSurfaceLockReadOnly, NULL);
    return out;
}
static void back(void) {
    if (busy || (down && !wheeling)) return;
    endWheel();
    busy = YES;
    BOOL wasHidden = root.hidden;
    show(NO); // the pointer could be covering the arrow
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 60 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
        uint32_t *pixels = screenCopy();
        double x = 0, y = 0;
        BOOL ok = pixels && findBack(pixels, W, H, angle, px, py, &x, &y);
        free(pixels);
        show(!wasHidden);
        if (!ok) { printf("noback\n"); busy = NO; return; }
        finger(YES, x, y);
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 70 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            finger(NO, x, y);
            busy = NO;
        });
    });
}

// --- clipboard ------------------------------------------------------------------------------------
// UIKit is loaded only when sharing is asked for. Everything about the clipboard happens on clipQueue.
@interface NSObject (Pasteboard)
+ (id)generalPasteboard;
- (NSInteger)changeCount;
- (NSString *)string;
- (void)setItems:(NSArray *)items options:(NSDictionary *)o;
@end
static dispatch_queue_t clipQueue;
static BOOL sharing;
static NSInteger clipCount;
static double shareUntil; // a copy made just before switching back to the PC still counts
static double now(void) { return CACurrentMediaTime(); }

static id clipboard(void) {
    static Class c;
    if (!c) {
        dlopen("/System/Library/Frameworks/UIKit.framework/UIKit", RTLD_NOW);
        c = NSClassFromString(@"UIPasteboard");
    }
    return [c generalPasteboard];
}
static void checkClip(void) {
    if (!sharing || now() > shareUntil) return;
    NSInteger n = [clipboard() changeCount];
    if (n == clipCount) return;
    clipCount = n;
    NSData *d = [[clipboard() string] dataUsingEncoding:NSUTF8StringEncoding];
    if (d.length && d.length <= CLIP_LIMIT) printf("clip %s\n", [d base64EncodedStringWithOptions:0].UTF8String);
    else printf("clip\n");
}
static void share(BOOL on) {
    if (!clipQueue) {
        clipQueue = dispatch_queue_create("clipboard", DISPATCH_QUEUE_SERIAL);
        dispatch_source_t t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, clipQueue);
        dispatch_source_set_timer(t, DISPATCH_TIME_NOW, 250 * NSEC_PER_MSEC, 50 * NSEC_PER_MSEC);
        dispatch_source_set_event_handler(t, ^{ @autoreleasepool { checkClip(); } });
        dispatch_resume(t);
    }
    shareUntil = on ? INFINITY : now() + 1;
    if (on) dispatch_async(clipQueue, ^{ @autoreleasepool {
        sharing = YES;
        clipCount = [clipboard() changeCount];
    } });
}
static void setClip(const char *base64) {
    NSData *d = [[[NSData alloc] initWithBase64EncodedString:@(base64) options:0] autorelease];
    NSString *s = [[[NSString alloc] initWithData:d encoding:NSUTF8StringEncoding] autorelease];
    if (!s.length || !clipQueue) return;
    dispatch_sync(clipQueue, ^{ // finished before the Cmd+V that follows
        id board = clipboard();
        NSString **localOnly = dlsym(RTLD_DEFAULT, "UIPasteboardOptionLocalOnly"); // not on to other Apple devices
        [board setItems:@[@{@"public.utf8-plain-text": s}] options:localOnly && *localOnly ? @{*localOnly: @YES} : @{}];
        clipCount = [board changeCount];
    });
}

#include "video.h"

// --- commands -------------------------------------------------------------------------------------
static double lastHeard;

static void letGo(void) {
    dragging = NO;
    dragVX = dragVY = 0;
    endWheel();
    fingerNow(NO, fx, fy);
    for (int i = 0; i < 256; i++) key(i, NO);
    home(NO);
}
static void quit(void) {
    stopFigCapture();
    letGo();
    show(NO);
    usleep(100000); // let the last events leave
    _exit(0);
}
static void command(const char *s) {
    double a, b;
    int n, on, kbit, how = 0, used = 0;
    pcTime = 0;
    if (sscanf(s, "@%lf %n", &a, &used) == 1 && used) { pcTime = a / 1000; s += used; }
    if (sscanf(s, "m %lf %lf", &a, &b) == 2) {
        double x, y;
        toPortrait(a, b, &x, &y);
        px = clampTo(px + x, W); py = clampTo(py + y, H);
        if (wheeling) endWheel();
        if (down && !busy) moveDrag(px, py);
        draw();
    } else if (sscanf(s, "b %d", &on) == 1) {
        if (busy) return;
        endWheel();
        if (on) startDrag(px, py); else endDrag(px, py);
    } else if (sscanf(s, "w %lf %lf", &a, &b) == 2) {
        if (!busy) wheel(a, b);
    } else if (sscanf(s, "c %d %d", &n, &on) == 2) charKey(n, on);
    else if (sscanf(s, "k %d %d", &n, &on) == 2) key(n, on != 0);
    else if (sscanf(s, "home %d", &on) == 1) home(on != 0);
    else if (sscanf(s, "t %lf %lf %d", &a, &b, &on) == 3) {
        if (busy) return;
        endWheel();
        px = clampTo(a, W); py = clampTo(b, H);
        if (on) { if (!down) startDrag(px, py); else moveDrag(px, py); }
        else if (down) endDrag(px, py);
        draw();
    } else if (sscanf(s, "got %d", &n) == 1) { if (n > atomic_load(&confirmed)) atomic_store(&confirmed, n); }
    else if (sscanf(s, "video %d %d %d %d", &n, &on, &kbit, &how) >= 3) video(n, on, kbit, how);
    else if (!strcmp(s, "key")) atomic_store(&askKey, 1);
    else if (!strcmp(s, "time")) printf("time %.4f\n", now());
    else if (!strcmp(s, "release")) letGo();
    else if (!strcmp(s, "back")) back();
    else if (!strcmp(s, "show")) { shareUntil = INFINITY; show(YES); }
    else if (!strcmp(s, "hide")) { shareUntil = now() + 1; letGo(); show(NO); }
    else if (sscanf(s, "share %d", &on) == 1) share(on != 0);
    else if (!strncmp(s, "clip ", 5)) setClip(s + 5);
    else if (!strcmp(s, "p")) printf("pong\n");
}
static void readInput(void) {
    static char buf[CLIP_LIMIT * 4 / 3 + 65536];
    static size_t used;
    ssize_t n = read(0, buf + used, sizeof buf - 1 - used);
    if (n <= 0) quit(); // the PC has gone
    lastHeard = now();
    used += n;
    buf[used] = 0;
    char *line = buf, *end;
    while ((end = strchr(line, '\n'))) {
        *end = 0;
        if (end > line && end[-1] == '\r') end[-1] = 0;
        command(line);
        line = end + 1;
    }
    used -= line - buf;
    if (used == sizeof buf - 1) used = 0; // nonsense without line ends
    memmove(buf, line, used);
}

int main(void) {
    @autoreleasepool {
        setvbuf(stdout, NULL, _IOLBF, 0);
        signal(SIGPIPE, SIG_IGN);
        if (!loadInput() || !makePointer()) { printf("error could not start\n"); return 1; }

        dlopen("/System/Library/PrivateFrameworks/FrontBoardServices.framework/FrontBoardServices", RTLD_NOW);
        observer = [NSClassFromString(@"FBSOrientationObserver") new];
        angle = angleFor([observer activeInterfaceOrientation]);
        [observer setHandler:^(FBSOrientationUpdate *u) {
            int a = angleFor([u orientation]);
            dispatch_async(dispatch_get_main_queue(), ^{
                if (a == angle) return;
                angle = a;
                draw();
                printf("angle %d\n", a);
            });
        }];
        draw();
        startVSyncPacer();

        lastHeard = now();
        dispatch_source_t in = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, 0, 0, dispatch_get_main_queue());
        dispatch_source_set_event_handler(in, ^{ @autoreleasepool { readInput(); } });
        dispatch_resume(in);
        for (int *s = (int[]){SIGTERM, SIGHUP, SIGINT, 0}; *s; s++) {
            signal(*s, SIG_IGN);
            dispatch_source_t d = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, *s, 0, dispatch_get_main_queue());
            dispatch_source_set_event_handler(d, ^{ quit(); });
            dispatch_resume(d);
        }
        // Never leave a finger or key stuck down if the PC or the Wi-Fi drops.
        [NSTimer scheduledTimerWithTimeInterval:1 repeats:YES block:^(NSTimer *t) {
            double quiet = now() - lastHeard;
            if (quiet > QUIET_LIMIT * 3) quit();
            if (quiet > QUIET_LIMIT) { shareUntil = 0; letGo(); show(NO); }
        }];
        printf("ready %d\n", angle);
        CFRunLoopRun();
    }
    return 0;
}
