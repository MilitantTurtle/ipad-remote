# iPad Remote

Stream and control a jailbroken **iOS 12** iPad from a Windows PC at **55–60 fps**, or hand your PC's keyboard, mouse, and clipboard directly to the iPad's own screen with a hotkey.

No Cydia/Sileo screen-sharing tweaks, no VNC server, no background daemon, and no code injection into iOS system processes. Everything talks over a single on-demand SSH pipe to a standalone helper binary (`/var/root/ipad-remote/pointer`) that exits as soon as you close the window or disconnect — so rebooting into an unjailbroken state leaves iOS completely untouched.

<p align="center">
  <img src="assets/ipad-screen.png" alt="iPad Screen window streaming live H.264 video from an iOS 12 iPad" width="900">
</p>

---

## Features

- **`iPad Screen` (`remote/screen.py`)** — Live 55–60 fps hardware H.264 video window powered by iOS 12's built-in `FigScreenCaptureController` (`MediaToolbox`) and `VideoToolbox` hardware encoder, decoded with low-latency WebCodecs in Microsoft Edge WebView2.
- **`iPad Control` (`remote/control.py`)** — Synergy-style Windows tray app (Python standard library only). Press a hotkey (default `Ctrl + Windows`) to move your PC's mouse, keyboard, and clipboard onto the iPad itself, complete with an on-screen mouse pointer drawn above every iOS app; press the same hotkey to come back. If Wi-Fi blips mid-typing, it keeps your PC keyboard locked so keystrokes never leak into a PC window, buffers up to 1 second of typing for instant replay on quick reconnects, and raises a red alert banner after 1 second reminding you to press your hotkey to return to the PC.
- **60 Hz VSync touch & scroll pacing** — Coalesces uneven Wi-Fi packets onto the iPad's `CADisplayLink` refresh ticks so drags, flicks, and mouse-wheel scrolling stay smooth.
- **Universal keyboard layout matching** — Automatically translates what your Windows keyboard layout types (US, UK, German QWERTZ, French AZERTY, Nordic, Dvorak, `AltGr` symbols, etc.) into the exact hardware key combination your iPad's active keyboard layout expects, while keeping `Ctrl+C` / `Ctrl+V` working as `Cmd+C` / `Cmd+V`.
- **Two-way text clipboard** — Copy text on Windows and press `Ctrl+V` on the iPad (sent only when you paste), or copy text on the iPad and paste it on Windows.
- **Smart Back button** — Right-clicking (or pressing your mouse's side Back button) finds and taps the active iOS navigation bar's `‹` back arrow, or performs an iOS left-edge back-swipe in `iPad Screen` when no arrow is present.

<p align="center">
  <img src="assets/ipad-control.png" alt="iPad Control settings window on Windows" width="490">
</p>

<p align="center">
  <img src="assets/hud-banners.png" alt="Top-of-screen active control and disconnect-guard HUD banners" width="820">
</p>

---

## Requirements

- **iPad**: Any 64-bit (`arm64`) iPad running **jailbroken iOS 12** (tested on iPad Air 1, iOS 12.5.7 with Chimera; also compatible with unc0ver or checkra1n on iOS 12) with **OpenSSH** installed from Sileo or Cydia.
  - *Screen size note*: Default coordinates (`1536×2048`) match all 9.7-inch and 7.9-inch Retina iPads on iOS 12 (iPad Air 1 & 2, iPad 5th & 6th gen, iPad mini 2/3/4, iPad Pro 9.7"). For 10.5" (`1668×2224`) or 12.9" (`2048×2732`) iPad Pro models, update `W` and `H` at the top of `helper/pointer/pointer.m` and `remote/screen.html` before building.
- **Windows PC**: Windows 10 or 11 with:
  - Built-in Windows OpenSSH Client (`C:\Windows\System32\OpenSSH\ssh.exe`)
  - Microsoft Edge WebView2 Runtime (preinstalled on Windows 10/11)
  - **Python 3.10+** (with `tkinter`, included in the standard python.org Windows installer)
- **One-time build environment** (to compile the iPad helper): **WSL2 (Ubuntu)** on your Windows PC, a Linux machine, or macOS with Xcode command-line tools and `ldid`.

---

## Setup Guide

### 1. Prepare OpenSSH and key login on the iPad

1. Open **Sileo** or **Cydia** on your jailbroken iOS 12 iPad and install **OpenSSH**.
2. Find your iPad's Wi-Fi IP address in **Settings → Wi-Fi → ⓘ** (for example `192.168.1.50`).
   > **Tip:** Reserve a static DHCP lease for your iPad in your router settings so its IP address never changes.
3. *(Important)* If you have not already changed the default iOS SSH passwords (`alpine`), connect once with `ssh root@192.168.1.50` and run `passwd` and `passwd mobile`.
4. On your Windows PC, open **PowerShell** and create a dedicated SSH key for the iPad:
   ```powershell
   ssh-keygen -t ed25519 -f "$HOME\.ssh\ipad_ed25519" -N '""'
   ```
5. Copy the public key onto the iPad so `iPad Screen` and `iPad Control` can connect without a password prompt:
   ```powershell
   Get-Content "$HOME\.ssh\ipad_ed25519.pub" | ssh root@192.168.1.50 "mkdir -p /var/root/.ssh && chmod 700 /var/root/.ssh && cat >> /var/root/.ssh/authorized_keys && chmod 600 /var/root/.ssh/authorized_keys"
   ```
6. Confirm passwordless login works:
   ```powershell
   ssh -i "$HOME\.ssh\ipad_ed25519" root@192.168.1.50 "uname -a"
   ```

---

### 2. Build and install the iPad helper

The helper binary (`helper/pointer`) is cross-compiled for `arm64-apple-ios12.0`, signed with local entitlements via `ldid`, and copied to `/var/root/ipad-remote/pointer` on the iPad.

#### Option A: Build using WSL2 (Ubuntu) or Linux

1. In your WSL2 Ubuntu or Linux terminal, install the [Theos](https://theos.dev/docs/installation-linux) Linux iOS toolchain:
   ```bash
   sudo apt update
   sudo apt install -y bash curl git unzip xz-utils build-essential
   bash -c "$(curl -fsSL https://raw.githubusercontent.com/theos/theos/master/bin/install-theos)"
   ```
2. Add the **iOS 12.4 SDK** (`iPhoneOS12.4.sdk`, which includes private framework headers needed for iOS 12) from [theos/sdks](https://github.com/theos/sdks/releases):
   ```bash
   mkdir -p ~/theos/sdks
   curl -L https://github.com/theos/sdks/releases/latest/download/iPhoneOS12.4.sdk.tar.xz \
     | tar -xJ -C ~/theos/sdks
   ```
3. Copy your SSH key into WSL (or point `IPAD_KEY` at it with `chmod 600`), then build and deploy from the repository root:
   ```bash
   IPAD_HOST=root@192.168.1.50 IPAD_KEY=~/.ssh/ipad_ed25519 bash helper/deploy.sh pointer
   ```

#### Option B: Build on macOS

1. Install Xcode Command Line Tools and `ldid` (`brew install ldid`), and download `iPhoneOS12.4.sdk` from [theos/sdks](https://github.com/theos/sdks/releases).
2. Run:
   ```bash
   IOS_SDK=/path/to/iPhoneOS12.4.sdk IPAD_HOST=root@192.168.1.50 IPAD_KEY=~/.ssh/ipad_ed25519 bash helper/deploy.sh pointer
   ```

*(Optional)* You can also build and deploy the standalone diagnostic tool with `bash helper/deploy.sh probe`.

---

### 3. Set up and run on Windows

1. Install the Python dependency for `iPad Screen` (`iPad Control` uses only the Python standard library):
   ```powershell
   pip install -r requirements.txt
   ```
2. Launch **`iPad Control`** to configure your connection:
   ```powershell
   pythonw remote\control.py
   ```
   - Enter your **iPad SSH** address (for example `root@192.168.1.50`).
   - Confirm or browse to your **SSH key** (defaults to `C:\Users\<you>\.ssh\ipad_ed25519`).
   - Choose your preferred **Hotkey**, **Pointer speed**, and keyboard/clipboard options.
   - Closing the `iPad Control` window minimizes it to the Windows system tray by the clock (use `--tray` to start hidden).
3. Launch **`iPad Screen`** whenever you want the live 60 fps video window on your PC:
   ```powershell
   pythonw remote\screen.py
   ```

---

## Controls & Capture Modes

### Mouse & Keyboard

| Action | Behaviour |
| --- | --- |
| **Left click / drag** | Tap or drag on the iPad |
| **Right click / Mouse Back** | Tap the current app's `‹` back arrow (or edge-swipe back in `iPad Screen`) |
| **Middle click** | Home button (hold for Siri, or click **App switcher** in `iPad Screen`) |
| **Mouse wheel** | Smooth 60 Hz inertial scroll at the cursor position |
| **`Ctrl + C` / `V` / `X` / `A` / `Z`** | Sent as `Cmd` shortcuts on the iPad (toggleable in `iPad Control`) |
| **`F11`** *(in `iPad Screen`)* | Toggle full-screen mode (hover near the top edge to reveal the toolbar) |
| **`Ctrl + Windows`** *(in `iPad Control`)* | Toggle keyboard & mouse capture between Windows and the iPad |

### Capture Modes in `iPad Screen`

The toolbar dropdown in `iPad Screen` switches capture pipelines live without reconnecting:

- **Clone 1152×1536 (60 fps CBR)** *(default)* — Hardware display-clone pipeline (`FigScreenCaptureController`) at `1152×1536` with a 5 Mbit/s 1:1 per-frame rate cap for smooth 60 fps animations over Wi-Fi and zero idle traffic when the screen is still.
- **Clone 1344×1792 (sharper)** — Higher-resolution hardware display clone at 8 Mbit/s (sharpest 60 fps text on A7).
- **Clone 1536×2048 (full Retina)** — Native full-Retina hardware display clone at 10 Mbit/s (60 fps on A8X and newer iPads; ~50 fps on A7, where the hardware H.264 encoder caps out at 51 fps).
- **Mixed Redraw + Copy (1536×2048)** — Full Retina fallback combining `CARenderServerRenderDisplay` with `IOMobileFramebuffer` buffer copies.
- **Always Redraw (1536×2048)** — Full Retina fallback via `CARenderServerRenderDisplay` on every frame.
- **Buffer Copy Only (1 buffer)** — Zero extra GPU draw work on the iPad (~20–30 fps from the single framebuffer surface iOS exposes to user space).

---

## Performance Tuning for Older iPads (A7 / A8)

On first-generation 64-bit Retina iPads like the **iPad Air 1** and **iPad mini 2 / 3** (Apple A7), the GPU is memory-bandwidth-bound on iOS 12's multi-pass Gaussian blur overlays, and full-screen radial app-launch zooms change every H.264 macroblock at once.

Enabling two stock iOS 12 settings makes both the iPad itself and `iPad Screen` significantly smoother (and continues to apply even when unjailbroken):

1. **Settings → General → Accessibility → Increase Contrast → Reduce Transparency**
   - Replaces live Gaussian blurs (Today/Spotlight search, Control Center, Notification Center, Dock, folders) with solid fills so `Clone` mode adds zero GPU slowdown on the iPad (keeping the iPad's own display pinned at ~59 fps).
2. **Settings → General → Accessibility → Reduce Motion**
   - Replaces full-screen radial app-open/close zooms and Home-screen wallpaper parallax with a quick crossfade, eliminating H.264 bitrate spikes and catch-up lag when opening apps.

*(Optional)* If you deployed `helper/probe` (`bash helper/deploy.sh probe`), you can also check or toggle both settings at once over SSH without restarting SpringBoard:

```powershell
ssh -i "$HOME\.ssh\ipad_ed25519" root@192.168.1.50 "/var/root/ipad-remote/probe fast on"
```
(Use `probe fast off` to turn both back off, or `probe fast` to print their current state.)

---

## Running Tests

Offline unit and window tests run on Windows without needing an iPad connected:

```powershell
# Unit & hook tests for iPad Control (marks synthetic input so real typing/mouse are untouched)
python tests\test_control.py

# Tray & single-instance window test for iPad Control
python tests\test_window.py

# Full 60 fps WebCodecs + input end-to-end test for iPad Screen (requires Node.js, npm install, and ffmpeg in PATH)
npm install
node tests\screen.test.mjs python C:\Temp\ipad-screen-test
```

---

## Uninstalling from the iPad

Nothing outside `/var/root/ipad-remote` (and your key in `/var/root/.ssh/authorized_keys`) is placed on the iPad. To remove the helper completely:

```powershell
ssh -i "$HOME\.ssh\ipad_ed25519" root@192.168.1.50 "rm -rf /var/root/ipad-remote"
```

---

## License

Licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE.md).
