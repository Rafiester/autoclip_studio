#import <Cocoa/Cocoa.h>
#import <CommonCrypto/CommonDigest.h>
#import <CoreText/CoreText.h>
#import <Security/AuthSession.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

@interface BootstrapLauncherDelegate : NSObject <NSApplicationDelegate>
@property (strong) NSTask *activeTask;
@property (copy) NSString *checkoutRoot;
@property (assign) BOOL cancelled;
@property (assign) BOOL isDarkMode;
@property (assign) BOOL openDependencies;
@property (assign) int lockFd;
@property (strong) NSWindow *splashWindow;
@property (strong) NSTextField *splashStatusLabel;
@property (strong) NSProgressIndicator *splashBar;
@property (copy) NSString *pythonExecutable;
@property (copy) NSString *mainScript;
@property (strong) NSTimer *activationTimer;
@property (strong) NSTimer *splashTimer;
@property (copy) NSString *splashStatusPath;
@property (copy) NSString *splashReadyPath;
@property (assign) BOOL splashAcknowledged;
- (int)runEmbeddedApplication;
@end

@implementation BootstrapLauncherDelegate

static BOOL DetectDarkAppearance(void) {
    NSAppearance *app = [NSApp effectiveAppearance];
    NSAppearanceName best = [app bestMatchFromAppearancesWithNames:@[NSAppearanceNameDarkAqua, NSAppearanceNameAqua]];
    return [best isEqualToString:NSAppearanceNameDarkAqua];
}

static NSColor *ColCard(BOOL dark) {
    return dark ? [NSColor colorWithRed:0.102 green:0.110 blue:0.137 alpha:1.0]
                : [NSColor whiteColor];
}

static NSColor *ColBorder(BOOL dark) {
    return dark ? [NSColor colorWithRed:0.169 green:0.180 blue:0.220 alpha:1.0]
                : [NSColor colorWithRed:0.855 green:0.867 blue:0.894 alpha:1.0];
}

static NSColor *ColText(BOOL dark) {
    return dark ? [NSColor colorWithRed:0.961 green:0.961 blue:0.969 alpha:1.0]
                : [NSColor colorWithRed:0.094 green:0.102 blue:0.125 alpha:1.0];
}

static NSColor *ColMuted(BOOL dark) {
    return dark ? [NSColor colorWithRed:0.639 green:0.659 blue:0.710 alpha:1.0]
                : [NSColor colorWithRed:0.361 green:0.384 blue:0.439 alpha:1.0];
}

static NSString *ResolveCheckoutRoot(void) {
    NSString *bundlePath = [[NSBundle mainBundle] bundlePath];
    NSString *marker = [[[NSBundle mainBundle] resourcePath] stringByAppendingPathComponent:@"checkout_root.txt"];
    if ([[NSFileManager defaultManager] fileExistsAtPath:marker]) {
        NSString *saved = [[NSString stringWithContentsOfFile:marker encoding:NSUTF8StringEncoding error:nil]
            stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
        if (saved.length > 0 && [[NSFileManager defaultManager] fileExistsAtPath:[saved stringByAppendingPathComponent:@"main.py"]]) {
            return saved;
        }
    }
    NSString *parent = [bundlePath stringByDeletingLastPathComponent];
    for (int i = 0; i < 4; i++) {
        if ([[NSFileManager defaultManager] fileExistsAtPath:[parent stringByAppendingPathComponent:@"main.py"]]) {
            return parent;
        }
        parent = [parent stringByDeletingLastPathComponent];
    }
    return [[NSFileManager defaultManager] currentDirectoryPath];
}

static NSString *InstanceDirectory(void) {
    char temp[PATH_MAX];
    size_t length = confstr(_CS_DARWIN_USER_TEMP_DIR, temp, sizeof(temp));
    if (!length || length > sizeof(temp)) return nil;
    SecuritySessionId session = 0;
    if (SessionGetInfo(callerSecuritySession, &session, NULL) != errAuthorizationSuccess) session = 0;
    NSString *path = [[NSFileManager defaultManager] stringWithFileSystemRepresentation:temp length:strlen(temp)];
    return [path stringByAppendingPathComponent:[NSString stringWithFormat:@"com.autoclip.studio.%u", session]];
}

static NSString *ActivationPath(void) {
    return [InstanceDirectory() stringByAppendingPathComponent:@"activate"];
}

static void RequestActivation(void) {
    int fd = open(ActivationPath().fileSystemRepresentation, O_CREAT | O_WRONLY | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd >= 0) close(fd);
}

static int AcquireInstance(BOOL *alreadyRunning) {
    NSString *directory = InstanceDirectory();
    if (!directory || (mkdir(directory.fileSystemRepresentation, 0700) != 0 && errno != EEXIST)) return -1;
    NSString *lock = [directory stringByAppendingPathComponent:@"instance.lock"];
    int fd = open(lock.fileSystemRepresentation, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) return -1;
    if (flock(fd, LOCK_EX | LOCK_NB) == 0) return fd;
    *alreadyRunning = errno == EWOULDBLOCK;
    close(fd);
    return -1;
}

static NSString *AppSupportDir(void) {
    NSString *configured = [[[NSProcessInfo processInfo] environment] objectForKey:@"AUTOCLIP_DATA_DIR"];
    if (configured.length > 0) {
        if (!configured.isAbsolutePath) configured = [ResolveCheckoutRoot() stringByAppendingPathComponent:configured];
        [[NSFileManager defaultManager] createDirectoryAtPath:configured withIntermediateDirectories:YES attributes:nil error:nil];
        return configured;
    }
    NSString *appSupport = [NSSearchPathForDirectoriesInDomains(NSApplicationSupportDirectory, NSUserDomainMask, YES) firstObject];
    NSString *dir = [appSupport stringByAppendingPathComponent:@"AutoClip Studio"];
    [[NSFileManager defaultManager] createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
    return dir;
}

static NSString *LauncherLogPath(void) {
    NSString *logDir = [AppSupportDir() stringByAppendingPathComponent:@"logs"];
    [[NSFileManager defaultManager] createDirectoryAtPath:logDir withIntermediateDirectories:YES attributes:nil error:nil];
    return [logDir stringByAppendingPathComponent:@"launcher.log"];
}

static NSString *RedactSecrets(NSString *input) {
    if (input.length == 0) return @"";
    NSError *err = nil;
    NSRegularExpression *rx = [NSRegularExpression regularExpressionWithPattern:
        @"(?:AIza[\\w-]{35}|sk-[A-Za-z0-9_-]{20,}|((?:authorization|cookie|api[-_ ]?key|access_token|refresh_token|password)\\s*[:=]\\s*)[^\\s,;\"'<>]+)"
        options:NSRegularExpressionCaseInsensitive error:&err];
    if (!rx) return input;
    NSMutableString *out = [input mutableCopy];
    NSArray<NSTextCheckingResult *> *matches = [rx matchesInString:input options:0 range:NSMakeRange(0, input.length)];
    for (NSTextCheckingResult *m in [matches reverseObjectEnumerator]) {
        if ([m rangeAtIndex:1].location != NSNotFound) {
            NSString *prefix = [input substringWithRange:[m rangeAtIndex:1]];
            [out replaceCharactersInRange:m.range withString:[prefix stringByAppendingString:@"[REDACTED]"]];
        } else {
            [out replaceCharactersInRange:m.range withString:@"[REDACTED]"];
        }
    }
    return out;
}

static void AppendLogFile(NSString *path, NSString *line) {
    NSString *cleaned = RedactSecrets(line);
    if (cleaned.length == 0) return;
    if (![[NSFileManager defaultManager] fileExistsAtPath:path]) {
        [[NSFileManager defaultManager] createFileAtPath:path contents:nil attributes:nil];
    }
    NSFileHandle *fh = [NSFileHandle fileHandleForWritingAtPath:path];
    if (!fh) return;
    [fh seekToEndOfFile];
    NSString *entry = [cleaned hasSuffix:@"\n"] ? cleaned : [cleaned stringByAppendingString:@"\n"];
    [fh writeData:[entry dataUsingEncoding:NSUTF8StringEncoding]];
    [fh closeFile];
}

static void RegisterBundledPoppinsFonts(NSString *checkoutRoot) {
    NSArray<NSString *> *dirs = @[
        [checkoutRoot stringByAppendingPathComponent:@"autoclip_studio/assets/fonts/poppins"],
        [checkoutRoot stringByAppendingPathComponent:@"autoclip_studio/assets/fonts"]
    ];
    for (NSString *fontsDir in dirs) {
        NSArray<NSString *> *files = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:fontsDir error:nil];
        for (NSString *name in files) {
            if ([[name pathExtension].lowercaseString isEqualToString:@"ttf"]) {
                NSURL *url = [NSURL fileURLWithPath:[fontsDir stringByAppendingPathComponent:name]];
                CTFontManagerRegisterFontsForURL((__bridge CFURLRef)url, kCTFontManagerScopeProcess, NULL);
            }
        }
    }
}

static NSString *RuntimeRootForCheckout(NSString *checkoutRoot) {
    NSString *configured = [[[NSProcessInfo processInfo] environment] objectForKey:@"AUTOCLIP_RUNTIME_DIR"];
    if (configured.length > 0) {
        if (!configured.isAbsolutePath) configured = [checkoutRoot stringByAppendingPathComponent:configured];
        return configured;
    }
    NSFileManager *fm = [NSFileManager defaultManager];
    BOOL hasCheckout = [fm fileExistsAtPath:[checkoutRoot stringByAppendingPathComponent:@"main.py"]]
        && [fm fileExistsAtPath:[checkoutRoot stringByAppendingPathComponent:@"scripts/setup.py"]];
    if (!hasCheckout || [checkoutRoot rangeOfString:@".app/"].location != NSNotFound) {
        return [AppSupportDir() stringByAppendingPathComponent:@"runtime"];
    }
    return [checkoutRoot stringByAppendingPathComponent:@"runtime"];
}

static void EnsureRuntimeDirectories(NSString *runtimeRoot) {
    NSFileManager *fm = [NSFileManager defaultManager];
    NSArray<NSString *> *subdirs = @[
        runtimeRoot,
        [runtimeRoot stringByAppendingPathComponent:@"python"],
        [runtimeRoot stringByAppendingPathComponent:@"tools"],
        [runtimeRoot stringByAppendingPathComponent:@"models"],
        [runtimeRoot stringByAppendingPathComponent:@"cache"],
        [runtimeRoot stringByAppendingPathComponent:@"temp"],
        [runtimeRoot stringByAppendingPathComponent:@"cache/uv"],
        [runtimeRoot stringByAppendingPathComponent:@"cache/pycache"],
        [runtimeRoot stringByAppendingPathComponent:@"cache/huggingface"]
    ];
    for (NSString *dir in subdirs) {
        [fm createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
    }
}

static NSString *ResolveVenvPython(NSString *checkoutRoot) {
    NSString *rtRoot = RuntimeRootForCheckout(checkoutRoot);
    NSString *rtPy = [rtRoot stringByAppendingPathComponent:@"venv/bin/python3"];
    NSString *legacyRoot = [checkoutRoot stringByAppendingPathComponent:@".venv"];
    NSString *legacyPy = [legacyRoot stringByAppendingPathComponent:@"bin/python3"];
    NSString *legacyCfg = [legacyRoot stringByAppendingPathComponent:@"pyvenv.cfg"];
    NSFileManager *fm = [NSFileManager defaultManager];
    if (![fm fileExistsAtPath:rtPy] && [fm fileExistsAtPath:legacyPy] && [fm fileExistsAtPath:legacyCfg]) {
        return legacyPy;
    }
    return rtPy;
}

static NSMutableDictionary<NSString *, NSString *> *MergedEnvironment(NSDictionary<NSString *, NSString *> *extraEnv) {
    NSMutableDictionary *env = [NSMutableDictionary dictionaryWithDictionary:[[NSProcessInfo processInfo] environment]];
    NSString *existingPath = env[@"PATH"] ?: @"/usr/bin:/bin:/usr/sbin:/sbin";
    NSString *brewPaths = @"/opt/homebrew/opt/ffmpeg-full/bin:/opt/homebrew/bin:/usr/local/opt/ffmpeg-full/bin:/usr/local/bin";
    env[@"PATH"] = [NSString stringWithFormat:@"%@:%@", brewPaths, existingPath];
    env[@"PYTHONIOENCODING"] = @"utf-8";
    NSString *rtRoot = RuntimeRootForCheckout(ResolveCheckoutRoot());
    EnsureRuntimeDirectories(rtRoot);
    NSString *cacheDir = [rtRoot stringByAppendingPathComponent:@"cache"];
    NSString *modelsDir = [rtRoot stringByAppendingPathComponent:@"models"];
    env[@"AUTOCLIP_RUNTIME_DIR"] = rtRoot;
    env[@"AUTOCLIP_TEMP_DIR"] = [rtRoot stringByAppendingPathComponent:@"temp"];
    env[@"UV_PYTHON_INSTALL_DIR"] = [rtRoot stringByAppendingPathComponent:@"python"];
    env[@"UV_CACHE_DIR"] = [cacheDir stringByAppendingPathComponent:@"uv"];
    env[@"PYTHONPYCACHEPREFIX"] = [cacheDir stringByAppendingPathComponent:@"pycache"];
    env[@"HF_HOME"] = [cacheDir stringByAppendingPathComponent:@"huggingface"];
    env[@"HF_HUB_CACHE"] = modelsDir;
    env[@"HF_XET_CACHE"] = [cacheDir stringByAppendingPathComponent:@"huggingface/xet"];
    env[@"TORCH_HOME"] = [modelsDir stringByAppendingPathComponent:@"torch"];
    env[@"XDG_CACHE_HOME"] = [cacheDir stringByAppendingPathComponent:@"xdg"];
    env[@"DEEPFILTERNET_CACHE"] = [modelsDir stringByAppendingPathComponent:@"deepfilternet"];
    env[@"DF_CACHE_DIR"] = [modelsDir stringByAppendingPathComponent:@"deepfilternet"];
    if (extraEnv) [env addEntriesFromDictionary:extraEnv];
    return env;
}

static int RunWithTimeout(BootstrapLauncherDelegate *owner, NSString *exe, NSArray<NSString *> *args, NSString *cwd, NSTimeInterval timeoutSec, NSString **capturedOut) {
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:exe];
    task.arguments = args;
    task.currentDirectoryURL = [NSURL fileURLWithPath:cwd];
    task.environment = MergedEnvironment(nil);
    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = pipe;

    NSError *err = nil;
    @synchronized (owner) {
        if (owner.cancelled) return -1;
        if (![task launchAndReturnError:&err]) {
            if (capturedOut) *capturedOut = err.localizedDescription ?: @"Could not start process.";
            return -1;
        }
        owner.activeTask = task;
    }

    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block NSData *outData = nil;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        outData = [[pipe fileHandleForReading] readDataToEndOfFile];
        [task waitUntilExit];
        dispatch_semaphore_signal(done);
    });

    long timedOut = dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeoutSec * NSEC_PER_SEC)));
    if (timedOut != 0) {
        if (task.isRunning) {
            [task terminate];
            usleep(200000);
            if (task.isRunning) kill(task.processIdentifier, SIGKILL);
        }
        owner.activeTask = nil;
        if (capturedOut) *capturedOut = @"Process timed out.";
        return -2;
    }
    owner.activeTask = nil;
    NSString *text = outData ? [[NSString alloc] initWithData:outData encoding:NSUTF8StringEncoding] : @"";
    if (capturedOut) *capturedOut = text ?: @"";
    return task.terminationStatus;
}

static NSString *Sha256File(NSString *path) {
    NSData *data = [NSData dataWithContentsOfFile:path];
    if (!data) return @"";
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes, (CC_LONG)data.length, digest);
    NSMutableString *hex = [NSMutableString stringWithCapacity:CC_SHA256_DIGEST_LENGTH * 2];
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) [hex appendFormat:@"%02x", digest[i]];
    return hex;
}

- (BOOL)acquireBootstrapLock {
    NSString *lockPath = [AppSupportDir() stringByAppendingPathComponent:@"launcher_setup.lock"];
    self.lockFd = open(lockPath.fileSystemRepresentation, O_CREAT | O_RDWR, 0644);
    if (self.lockFd < 0) return YES;
    if (flock(self.lockFd, LOCK_EX | LOCK_NB) != 0) {
        close(self.lockFd);
        self.lockFd = -1;
        return NO;
    }
    return YES;
}

- (void)releaseBootstrapLock {
    if (self.lockFd >= 0) {
        flock(self.lockFd, LOCK_UN);
        close(self.lockFd);
        self.lockFd = -1;
    }
}

- (void)showImmediateSplash {
    BOOL dark = self.isDarkMode;
    NSRect frame = NSMakeRect(0, 0, 420, 188);
    NSWindow *w = [[NSWindow alloc] initWithContentRect:frame
                                              styleMask:NSWindowStyleMaskBorderless
                                                backing:NSBackingStoreBuffered
                                                  defer:NO];
    w.releasedWhenClosed = NO;
    [w center];
    w.level = NSFloatingWindowLevel;
    w.backgroundColor = [NSColor clearColor];
    w.opaque = NO;
    w.hasShadow = YES;

    NSView *content = [[NSView alloc] initWithFrame:frame];
    content.wantsLayer = YES;
    content.layer.cornerRadius = 16.0;
    content.layer.masksToBounds = YES;
    content.layer.backgroundColor = ColCard(dark).CGColor;
    content.layer.borderWidth = 1.0;
    content.layer.borderColor = ColBorder(dark).CGColor;

    NSString *logoPath = [self.checkoutRoot stringByAppendingPathComponent:@"autoclip_studio/assets/symbol.png"];
    if (![[NSFileManager defaultManager] fileExistsAtPath:logoPath]) {
        logoPath = [self.checkoutRoot stringByAppendingPathComponent:@"autoclip_studio/assets/AutoClipTrans.png"];
    }
    if ([[NSFileManager defaultManager] fileExistsAtPath:logoPath]) {
        NSImageView *iv = [[NSImageView alloc] initWithFrame:NSMakeRect(192, 122, 36, 36)];
        iv.imageScaling = NSImageScaleProportionallyUpOrDown;
        iv.image = [[NSImage alloc] initWithContentsOfFile:logoPath];
        [content addSubview:iv];
    }

    NSTextField *title = [NSTextField labelWithString:@"AutoClip Studio"];
    title.frame = NSMakeRect(24, 86, 372, 28);
    title.alignment = NSTextAlignmentCenter;
    title.font = [NSFont fontWithName:@"Poppins-Light" size:20.0] ?: [NSFont systemFontOfSize:20.0 weight:NSFontWeightLight];
    title.textColor = ColText(dark);
    [content addSubview:title];

    NSTextField *status = [NSTextField labelWithString:@"Searching for Brain Cells..."];
    status.frame = NSMakeRect(28, 36, 364, 18);
    status.alignment = NSTextAlignmentLeft;
    status.font = [NSFont fontWithName:@"Poppins-Light" size:11.0] ?: [NSFont systemFontOfSize:11.0 weight:NSFontWeightLight];
    status.textColor = ColMuted(dark);
    [content addSubview:status];
    self.splashStatusLabel = status;

    NSProgressIndicator *bar = [[NSProgressIndicator alloc] initWithFrame:NSMakeRect(28, 22, 364, 4)];
    bar.indeterminate = YES;
    bar.style = NSProgressIndicatorStyleBar;
    bar.minValue = 0.0;
    bar.maxValue = 100.0;
    [bar startAnimation:nil];
    [content addSubview:bar];
    self.splashBar = bar;

    w.contentView = content;
    [w makeKeyAndOrderFront:nil];
    self.splashWindow = w;
}

- (void)activateBootstrapWindow {
    if (!self.splashWindow) return;
    [[NSRunningApplication currentApplication] activateWithOptions:0];
    if (self.splashWindow.isMiniaturized) [self.splashWindow deminiaturize:nil];
    [self.splashWindow makeKeyAndOrderFront:nil];
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)application hasVisibleWindows:(BOOL)visible {
    if (self.pythonExecutable) RequestActivation();
    else [self activateBootstrapWindow];
    return NO;
}

- (void)closeImmediateSplash {
    [self.splashTimer invalidate];
    self.splashTimer = nil;
    [self.splashWindow close];
    self.splashWindow = nil;
    if (self.splashStatusPath) [[NSFileManager defaultManager] removeItemAtPath:self.splashStatusPath error:nil];
    if (self.splashReadyPath) [[NSFileManager defaultManager] removeItemAtPath:self.splashReadyPath error:nil];
}

- (void)applicationWillTerminate:(NSNotification *)notification {
    @synchronized (self) { self.cancelled = YES; }
    NSTask *task = self.activeTask;
    if (task && task.isRunning) {
        pid_t pid = task.processIdentifier;
        [task terminate];
        usleep(200000);
        if (task.isRunning && pid > 0) kill(pid, SIGKILL);
    }
    self.activeTask = nil;
    [self releaseBootstrapLock];
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    self.lockFd = -1;
    self.checkoutRoot = ResolveCheckoutRoot();
    RegisterBundledPoppinsFonts(self.checkoutRoot);
    self.isDarkMode = DetectDarkAppearance();
    self.openDependencies = [[[NSProcessInfo processInfo] arguments] containsObject:@"--setup"];
    self.activationTimer = [NSTimer scheduledTimerWithTimeInterval:0.12 repeats:YES block:^(NSTimer *timer) {
        if (unlink(ActivationPath().fileSystemRepresentation) == 0) [self activateBootstrapWindow];
    }];

    NSString *rtRoot = RuntimeRootForCheckout(self.checkoutRoot);
    EnsureRuntimeDirectories(rtRoot);
    [self showImmediateSplash];

    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        NSString *venvPy = ResolveVenvPython(self.checkoutRoot);
        NSString *setupPy = [self.checkoutRoot stringByAppendingPathComponent:@"scripts/setup.py"];
        NSString *mainPy = [self.checkoutRoot stringByAppendingPathComponent:@"main.py"];
        NSFileManager *fm = [NSFileManager defaultManager];

        if ([fm fileExistsAtPath:venvPy]) {
            NSString *checkOut = nil;
            int rc = RunWithTimeout(self, venvPy, @[setupPy, @"--check-gui"], self.checkoutRoot, 20.0, &checkOut);
            if (rc == 0) {
                dispatch_async(dispatch_get_main_queue(), ^{
                    [self launchMainApp:venvPy mainScript:mainPy];
                });
                return;
            }
            AppendLogFile(LauncherLogPath(), [NSString stringWithFormat:@"[launcher] GUI check exited %d:\n%@", rc, checkOut ?: @""]);
        }

        if (![self acquireBootstrapLock]) {
            dispatch_async(dispatch_get_main_queue(), ^{
                [self closeImmediateSplash];
                NSAlert *alert = [[NSAlert alloc] init];
                alert.messageText = @"AutoClip Studio Initialization Running";
                alert.informativeText = @"Another AutoClip Studio instance is preparing the UI runtime.";
                [alert runModal];
                [NSApp terminate:nil];
            });
            return;
        }

        @try {
            dispatch_async(dispatch_get_main_queue(), ^{
                self.splashStatusLabel.stringValue = @"Preparing Python runtime...";
            });
            NSString *toolsDir = [rtRoot stringByAppendingPathComponent:@"tools"];
            NSString *uvPath = [toolsDir stringByAppendingPathComponent:@"uv"];
            [fm createDirectoryAtPath:toolsDir withIntermediateDirectories:YES attributes:nil error:nil];

            int bootRc = -1;
            NSString *bootOut = nil;
            if ([fm fileExistsAtPath:venvPy]) {
                bootRc = RunWithTimeout(self, venvPy, @[setupPy, @"--bootstrap-gui", @"--no-tests"], self.checkoutRoot, 300.0, &bootOut);
            }
            if (bootRc != 0 && !self.cancelled) {
                if (![fm fileExistsAtPath:uvPath]) {
                    NSString *toolchainPath = [self.checkoutRoot stringByAppendingPathComponent:@"scripts/toolchain.json"];
                    NSData *tcData = [NSData dataWithContentsOfFile:toolchainPath];
                    NSDictionary *tc = tcData ? [NSJSONSerialization JSONObjectWithData:tcData options:0 error:nil] : nil;
                    NSDictionary *uvSpec = tc[@"uv_macos_arm64"];
                    NSString *urlStr = uvSpec[@"url"];
                    NSString *sha = uvSpec[@"sha256"];
                    if (urlStr.length > 0) {
                        NSString *tarPath = [toolsDir stringByAppendingPathComponent:@"uv-arm64.tar.gz"];
                        NSData *dl = [NSData dataWithContentsOfURL:[NSURL URLWithString:urlStr]];
                        if (dl.length > 0) {
                            [dl writeToFile:tarPath atomically:YES];
                            if (sha.length == 0 || [[Sha256File(tarPath) lowercaseString] isEqualToString:[sha lowercaseString]]) {
                                NSString *tarOut = nil;
                                RunWithTimeout(self, @"/usr/bin/tar", @[@"-xzf", tarPath, @"-C", toolsDir, @"--strip-components=1"], self.checkoutRoot, 60.0, &tarOut);
                            }
                            [fm removeItemAtPath:tarPath error:nil];
                        }
                    }
                }
                if ([fm fileExistsAtPath:uvPath] && !self.cancelled) {
                    dispatch_async(dispatch_get_main_queue(), ^{
                        self.splashStatusLabel.stringValue = @"Setting up Qt interface runtime...";
                    });
                    bootRc = RunWithTimeout(
                        self,
                        uvPath,
                        @[@"run", @"--no-project", @"--managed-python", @"--python", @"3.12", @"--", @"python3", setupPy, @"--bootstrap-gui", @"--no-tests"],
                        self.checkoutRoot,
                        600.0,
                        &bootOut
                    );
                }
            }
            if (bootOut.length > 0) {
                AppendLogFile(LauncherLogPath(), bootOut);
            }

            if (bootRc == 0 && !self.cancelled) {
                NSString *resolvedPy = ResolveVenvPython(self.checkoutRoot);
                dispatch_async(dispatch_get_main_queue(), ^{
                    [self launchMainApp:resolvedPy mainScript:mainPy];
                });
                return;
            }

            dispatch_async(dispatch_get_main_queue(), ^{
                [self closeImmediateSplash];
                NSAlert *alert = [[NSAlert alloc] init];
                alert.messageText = @"AutoClip Studio could not start";
                alert.informativeText = [NSString stringWithFormat:@"Headless UI bootstrap failed.\n\nLauncher log: %@", LauncherLogPath()];
                [alert runModal];
                [NSApp terminate:nil];
            });
        }
        @finally {
            [self releaseBootstrapLock];
        }
    });
}

- (void)launchMainApp:(NSString *)pythonExe mainScript:(NSString *)mainPy {
    self.pythonExecutable = pythonExe;
    self.mainScript = mainPy;
    [self.activationTimer invalidate];
    self.activationTimer = nil;
    if (!self.splashWindow) [self showImmediateSplash];
    // End the bootstrap loop so Qt can own the AppKit event loop on this thread.
    [NSApp stop:nil];
    [NSApp postEvent:[NSEvent otherEventWithType:NSEventTypeApplicationDefined location:NSZeroPoint
                                     modifierFlags:0 timestamp:0 windowNumber:0 context:nil
                                           subtype:0 data1:0 data2:0] atStart:NO];
}

static void *OpenPythonRuntime(NSString *python) {
    NSString *resolved = python.stringByResolvingSymlinksInPath;
    NSString *fallback = [resolved.stringByDeletingLastPathComponent stringByDeletingLastPathComponent];
    NSString *configPath = [[python.stringByDeletingLastPathComponent stringByDeletingLastPathComponent]
        stringByAppendingPathComponent:@"pyvenv.cfg"];
    NSString *configuration = [NSString stringWithContentsOfFile:configPath encoding:NSUTF8StringEncoding error:nil];
    NSString *home = nil;
    NSString *version = [resolved.lastPathComponent stringByReplacingOccurrencesOfString:@"python" withString:@""];
    for (NSString *line in [configuration componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet]) {
        NSRange separator = [line rangeOfString:@"="];
        if (separator.location == NSNotFound) continue;
        NSCharacterSet *spaces = NSCharacterSet.whitespaceAndNewlineCharacterSet;
        NSString *key = [[line substringToIndex:separator.location] stringByTrimmingCharactersInSet:spaces];
        NSString *value = [[line substringFromIndex:separator.location + 1] stringByTrimmingCharactersInSet:spaces];
        if ([key isEqualToString:@"home"]) home = value;
        if ([key isEqualToString:@"version"] || [key isEqualToString:@"version_info"]) {
            NSArray *parts = [value componentsSeparatedByString:@"."];
            if (parts.count >= 2) version = [NSString stringWithFormat:@"%@.%@", parts[0], parts[1]];
        }
    }
    for (NSString *base in @[(home.length ? home.stringByDeletingLastPathComponent : fallback), fallback]) {
        NSString *library = [base stringByAppendingPathComponent:[NSString stringWithFormat:@"lib/libpython%@.dylib", version]];
        void *runtime = dlopen(library.fileSystemRepresentation, RTLD_NOW | RTLD_GLOBAL);
        if (runtime) return runtime;
        NSString *framework = [base stringByAppendingPathComponent:@"Python"];
        runtime = dlopen(framework.fileSystemRepresentation, RTLD_NOW | RTLD_GLOBAL);
        if (runtime) return runtime;
    }
    return NULL;
}

- (int)runEmbeddedApplication {
    void *runtime = OpenPythonRuntime(self.pythonExecutable);
    int (*entry)(int, char **) = runtime ? dlsym(runtime, "Py_BytesMain") : NULL;
    if (!entry || chdir(self.checkoutRoot.fileSystemRepresentation) != 0) {
        const char *detail = !entry ? dlerror() : strerror(errno);
        NSString *message = detail ? [NSString stringWithUTF8String:detail] : @"Python could not be initialized.";
        AppendLogFile(LauncherLogPath(), message);
        [self closeImmediateSplash];
        NSAlert *alert = [[NSAlert alloc] init];
        alert.messageText = @"AutoClip Studio could not start";
        alert.informativeText = [NSString stringWithFormat:@"%@\n\nLauncher log: %@", message, LauncherLogPath()];
        [alert runModal];
        return 1;
    }

    NSMutableDictionary *environment = MergedEnvironment(nil);
    setenv("AUTOCLIP_MANAGED_LAUNCH", "1", 1);
    for (NSString *key in @[@"PATH", @"PYTHONIOENCODING"]) {
        setenv(key.UTF8String, [environment[key] UTF8String], 1);
    }
    setenv("PYTHONEXECUTABLE", self.pythonExecutable.fileSystemRepresentation, 1);
    if (self.splashWindow) {
        NSString *token = NSUUID.UUID.UUIDString;
        NSString *dir = LauncherLogPath().stringByDeletingLastPathComponent;
        self.splashStatusPath = [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"splash-status-%@.txt", token]];
        self.splashReadyPath = [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"splash-ready-%@.flag", token]];
        self.splashStatusLabel.stringValue = @"Starting AutoClip Studio…";
        setenv("AUTOCLIP_SPLASH_STATUS", self.splashStatusPath.fileSystemRepresentation, 1);
        setenv("AUTOCLIP_SPLASH_READY_FILE", self.splashReadyPath.fileSystemRepresentation, 1);
        self.splashTimer = [NSTimer scheduledTimerWithTimeInterval:0.05 repeats:YES block:^(NSTimer *timer) {
            if ([[NSFileManager defaultManager] fileExistsAtPath:self.splashReadyPath]) {
                self.splashAcknowledged = YES;
                [self closeImmediateSplash];
                return;
            }
            NSString *raw = [NSString stringWithContentsOfFile:self.splashStatusPath encoding:NSUTF8StringEncoding error:nil];
            NSArray *parts = [raw componentsSeparatedByString:@"|"];
            if (parts.count > 1 && [parts[1] length]) {
                self.splashStatusLabel.stringValue = parts[1];
                double percent = [parts[0] doubleValue];
                self.splashBar.indeterminate = NO;
                self.splashBar.doubleValue = MIN(100.0, MAX(0.0, percent <= 1.0 ? 100.0 * percent : percent));
            }
        }];
    }
    int argcOut = self.openDependencies ? 3 : 2;
    char *arg0 = strdup(self.pythonExecutable.fileSystemRepresentation);
    char *arg1 = strdup(self.mainScript.fileSystemRepresentation);
    char *arg2 = self.openDependencies ? strdup("--open-dependencies") : NULL;
    char *args[] = {arg0, arg1, arg2, NULL};
    int result = entry(argcOut, args);
    free(arg0);
    free(arg1);
    if (arg2) free(arg2);
    BOOL reported = self.splashAcknowledged || [[NSFileManager defaultManager] fileExistsAtPath:self.splashReadyPath];
    [self closeImmediateSplash];
    if (result && !reported) {
        NSString *message = [NSString stringWithFormat:@"The embedded Python runtime exited with code %d.\n\nApplication log: %@",
                             result, [AppSupportDir() stringByAppendingPathComponent:@"logs/autoclip.log"]];
        AppendLogFile(LauncherLogPath(), message);
        NSAlert *alert = [[NSAlert alloc] init];
        alert.messageText = @"AutoClip Studio could not start";
        alert.informativeText = message;
        [alert runModal];
    }
    return result;
}

@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        BOOL alreadyRunning = NO;
        int fd = AcquireInstance(&alreadyRunning);
        if (alreadyRunning) {
            RequestActivation();
            return 0;
        }
        if (fd < 0) {
            [NSApplication sharedApplication];
            NSAlert *alert = [[NSAlert alloc] init];
            alert.messageText = @"AutoClip Studio could not start";
            alert.informativeText = @"The app could not open its session lock. Check that your macOS temporary folder is writable.";
            [alert runModal];
            return 1;
        }
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        BootstrapLauncherDelegate *delegate = [[BootstrapLauncherDelegate alloc] init];
        app.delegate = delegate;
        [app run];
        if (!delegate.pythonExecutable) return 0;
        char inherited[32];
        snprintf(inherited, sizeof(inherited), "%d", fd);
        setenv("AUTOCLIP_MACOS_INSTANCE_FD", inherited, 1);
        return [delegate runEmbeddedApplication];
    }
}
