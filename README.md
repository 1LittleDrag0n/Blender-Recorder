# Blender-Recorder

*!(Just an average timelapse screen recorder for Blender)*. uWu.
Go ahead and try it, see what's there.

Built for **Crazy-Penguins** (Wayland + X11). It was originally made for Windows some time ago, But then I became a penguin🫠 and converted it to the penguins way without worrying about Windows stuff, but I didn't remove all the stuff there, so it'll still be there to make it usable on Windows. But now I have no way to make it and test if it works on Windows anymore. 🖕Windows🖕. So no more Windows in my room, Hu HU ~. So I won't be giving any more updates for Windows support. Btw, feel free to contribute to keep Windows support alive.

---

## Why this exists
Just to prove you've actually done your work and stop being accused of being an AI bot.

---

## 📦 Install

**1. Grab the deps** (most of these maybe already on your system)

```bash
sudo pacman -S --needed python-gobject gstreamer gst-plugins-base gst-plugins-good gst-plugin-pipewire gdk-pixbuf2
```

You also need a portal backend for your desktop:

| Desktop | Package |
|---|---|
| KDE Plasma | `xdg-desktop-portal-kde` |
| GNOME | `xdg-desktop-portal-gnome` |
| Hyprland | `xdg-desktop-portal-hyprland` |
| Sway / wlroots | `xdg-desktop-portal-wlr` |
| Cinnamon / XFCE | `xdg-desktop-portal-gtk` |

<sub>Not on Arch? Same packages, different manager. Debian/Ubuntu: `python3-gi gstreamer1.0-plugins-good gstreamer1.0-pipewire`. Fedora: `python3-gobject gstreamer1-plugins-good pipewire-gstreamer`.</sub>

**2. Download the latest release zip**

**3. Drag n Drop in to blender then save preferences**

**4. Find it in the 3D Viewport sidebar** (press `N`) under the **Blender Recorder** tab

---

## How to use

1. **Set your output folder** — where the frames land
2. **Set the interval** — seconds between shots. `0.3`–`1.0` is the sweet spot. Lower = smoother but way more files
3. **Pick PNG or JPEG** — JPEG with quality ~90 if you care about disk space, PNG if you want it lossless
4. **Hit Start Recording** — a picker pops up, choose your screen or just the Blender window
5. **Go make something cool**
6. **Hit Stop** when you're done. Start again later and it picks up right where it left off, even across Blender restarts
7. **Manage Timelapse Video** — opens a video editing workspace with all your frames loaded as an image sequence, ready to trim and export

> The picker shows up **every time** you hit Start. That's on purpose — it's how you switch between "whole screen" and "just Blender" without digging through settings. Some desktops even let you crop a region, which is great for framing just the viewport.

---
