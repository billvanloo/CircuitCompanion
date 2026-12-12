# Raspberry Pi SD card setup

Takes a blank SD card to a Pi that logs into the desktop and opens the display
full screen on the 7″ panel, reading the Circuit over USB. This covers hardware
phase 3 ("Deploy the display") in `CLAUDE.md`. The wiring is in
`docs/wiring.svg`.

The full desktop image was chosen over Lite on 2026-12-11 because it makes the
Pi easier to work on later: you can plug in a keyboard and mouse, or connect
remotely, and get a normal desktop. It also removes the main unknown of a Lite
build, which was whether pygame can draw with no desktop running. The costs are
a slower boot, which matters less now that Live doesn't depend on the Pi, and
more background load. That extra load only matters on a Pi 3 (step 9).

**The whole guide has been run on the real Pi** (a Pi 3 with 1 GB,
2026-12-11). On the Hosyond panel, the app's full-screen window covers the taskbar, and
touch reaches the app as clicks, with no X11 fallback needed. If a future build
behaves differently, update this file with what actually happens on the
hardware.

## What you need

- A microSD card, 32 GB or larger, rated A1 or A2. The desktop image takes
  roughly 6–8 GB after updates.
- The Mac, with [Raspberry Pi Imager](https://www.raspberrypi.com/software/)
  installed.
- Wi-Fi for setup. Setup is done over SSH from the Mac. A keyboard and mouse
  are optional and handy for the desktop steps.
- The Pi with the panel attached and powered as in the spec table, and the
  Circuit on its USB port. The Circuit can be off for steps 1–6.

## 1. Flash the card

In Imager:

1. **Device:** Raspberry Pi 4 (or 3, if building on a 3B/3B+/3A+).
2. **OS:** **Raspberry Pi OS (64-bit)**, the desktop version. Don't choose
   "Full", which adds office and teaching software this build doesn't need.
   Use 64-bit because pygame-ce publishes 64-bit ARM wheels. On 32-bit, pip
   may compile pygame-ce from source, which is how the missing-font-module
   failure happened on the Mac.
3. **Storage:** the SD card.
4. **Customisation** (Imager offers this before writing; don't skip it):
   - Hostname: `circuit-pi`
   - Username and password: your choice. The commands below use `$USER` and
     `~`, so they work with any username.
   - Wi-Fi: studio network SSID and password, with the country set.
   - Locale: `America/Detroit`, US keyboard.
   - SSH: enabled. Public-key authentication is better if you have a key on the
     Mac (`~/.ssh/id_ed25519.pub`); otherwise use a password.

Filling in the customisation also skips the first-boot setup wizard, which
would otherwise wait on the panel for someone to tap through it.

Write the card, put it in the Pi, and power it up.

**Allow about five minutes before judging anything.** The first boot applies
the Imager settings, resizes the filesystem and reboots once. During that time
the panel shows the boot splash and then goes dark, and SSH may refuse
connections. Both are normal. On the first build they looked like a dead panel
and a missing SSH server, and both were fine once the first boot finished.

## 2. Connect and update

From the Mac:

```bash
ssh circuit-pi.local
```

If you get `Connection refused`, the Pi is on the network and found by name,
but SSH isn't accepting connections. First make sure the first boot has had
its five minutes, then unplug and replug the power and try again. If it's
still refused, SSH didn't get enabled in Imager. Power off, put the card in the
Mac, where it mounts as `bootfs`, and create an empty `ssh` file. Raspberry Pi
OS turns SSH on when it finds that file at boot, then deletes it:

```bash
touch /Volumes/bootfs/ssh && diskutil eject /Volumes/bootfs
```

On the Pi:

```bash
sudo apt update && sudo apt full-upgrade -y && sudo reboot
```

## 3. Panel

Nothing to configure. The Hosyond panel is detected automatically by the
stock `display_auto_detect=1` setting. On 2026-12-11 the panel ran the desktop
with no panel line in `config.txt`.

If the panel is still dark after the first boot has finished and you've
power-cycled once, check Hosyond's manual for the overlay it specifies. For
panels that emulate the official display it's usually this one:

```bash
echo 'dtoverlay=vc4-kms-dsi-7inch' | sudo tee -a /boot/firmware/config.txt && sudo reboot
```

If the panel ends up mounted upside down in the enclosure, rotate it in the
desktop's Screen Configuration tool rather than in `config.txt`.

Don't add `dtoverlay=dwc2` or any USB-gadget setup. That belonged to the bridge
plan dropped on 2026-10-13. Now the Pi is only a USB host. The stock
`config.txt` already contains `dtoverlay=dwc2,dr_mode=host`, normally under a
`[cm5]` section, so it applies only to the Compute Module 5. It's also host
mode, not gadget mode. Leave it as it is. To see which section each line is
in:

```bash
grep -nE '^\[|^dtoverlay' /boot/firmware/config.txt
```

## 4. Desktop settings

```bash
sudo raspi-config
```

Change two settings:

- **System Options → Boot / Auto Login → Desktop Autologin.** Imager usually
  sets this already. Confirm it, because autostart in step 8 depends on the
  desktop logging in on its own.
- **Display Options → Screen Blanking → No.** Without this, the panel goes
  blank after ten minutes of no keyboard or mouse input, which is any
  ten-minute stretch of a jam.

Optionally, also set **Interface Options → VNC → Yes**. That lets you reach the
desktop from the Mac with a VNC viewer, with no keyboard attached to the Pi.

Reboot when raspi-config offers to. Both settings were confirmed on the first
build (2026-12-11). raspi-config doesn't show the current blanking state
before you choose, so answer No regardless. To prove blanking is off, leave the
Pi untouched for ten minutes and check the panel is still lit. Knob moves don't
count, because they don't wake the desktop.

If the desktop warns that drawing the desktop is using a large amount of
memory, open Control Centre on the Pi and turn off **Active Desktop**. That
warning appeared on the first build (2026-12-11), and turning off Active
Desktop was the fix used. The display app runs full screen over the desktop, so it
doesn't need the desktop itself to be drawn.

## 5. System packages

```bash
sudo apt install -y git python3-venv python3-dev build-essential libasound2-dev
```

- `git` and `python3-venv` normally come with the desktop image; apt skips them
  if they're already installed.
- `libasound2-dev` and `build-essential` are there in case pip has to build
  `python-rtmidi`, which happens if no prebuilt wheel matches this Python
  version. They cost nothing if pip doesn't need them.

## 6. Code and Python environment

```bash
git clone https://github.com/billvanloo/CircuitCompanion.git ~/CircuitCompanion
python3 -m venv ~/circuit-env
~/circuit-env/bin/pip install -r ~/CircuitCompanion/requirements.txt
```

If the GitHub repo is private, the clone will ask for credentials. The simplest
fix is to push the code from the Mac instead, which is also the quickest way to
try changes on the Pi later:

```bash
rsync -av --exclude .git --exclude library.json --exclude setlist.json --exclude backups --exclude __pycache__ ~/Documents/GitHub/CircuitCompanion/ circuit-pi.local:CircuitCompanion/
```

Run these checks before involving the panel or the Circuit. Neither needs a
display or hardware:

```bash
cd ~/CircuitCompanion && ~/circuit-env/bin/python test_scanner.py
```

```bash
cd ~/CircuitCompanion && SDL_VIDEODRIVER=dummy ~/circuit-env/bin/python circuit_display.py --demo --screenshot /tmp/demo.png && ls -l /tmp/demo.png
```

Confirm the font module is present, since that's the failure seen on the Mac:

```bash
~/circuit-env/bin/python -c "import pygame.font; pygame.font.init(); print('font ok')"
```

To check the screenshot itself, copy it to the Mac. It should look like
`--demo` does there:

```bash
scp circuit-pi.local:/tmp/demo.png ~/Desktop/
```

All three checks passed on 2026-12-11. pip installed pygame-ce 2.5.8 (SDL
2.32.10) for Python 3.13.5 as a prebuilt package, font module included, with
nothing compiled from source.

## 7. First real run

Turn the Circuit on, then:

```bash
amidi -l
```

The Circuit should be listed. The app opens the first MIDI port with "circuit"
in its name, so this is enough.

An app started over SSH doesn't open on the Pi's screen by default. Either run
it from a terminal on the Pi's desktop, or tell it which display to use from
the SSH session:

```bash
cd ~/CircuitCompanion && WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/$(id -u) ~/circuit-env/bin/python circuit_display.py --fullscreen
```

`wayland-0` is the usual name for the desktop's display. If the app reports
that it can't find a display, list the actual name:

```bash
ls /run/user/$(id -u)/
```

Check five things:

- The panel fills edge to edge, with no taskbar showing.
- Turning a macro knob lights its ring.
- Changing a patch updates the names.
- Tapping a library category chip filters the grid. That confirms touch is
  arriving as clicks.
- The ring follows the knob without visible lag.

All five held on the first build (2026-12-11), with the default Wayland
setup.

Stop the app with Ctrl-C in the SSH session, or Esc on an attached keyboard.

If the taskbar stays on top, or touch or drawing misbehave, force SDL onto the
desktop's X11 compatibility layer and compare. Replace `WAYLAND_DISPLAY=...`
in the command above with `SDL_VIDEODRIVER=x11 DISPLAY=:0`. If that version
behaves better, set the same variables in the step 8 script.

If touch does nothing at all, check whether the kernel sees a touch controller:

```bash
grep -A4 -i touch /proc/bus/input/devices
```

If nothing is listed, the panel overlay from step 3 is wrong or missing.

## 8. Start on login

The app has to start inside the desktop session; a system service started at
boot wouldn't be able to reach the screen. Use a small launcher script plus a
standard desktop autostart entry.

The script restarts the app if it crashes, but not if you press Esc. A crash
exits with an error, while Esc exits cleanly, so on a keyboard-attached Pi Esc
still gets you to the desktop.

```bash
cat > ~/CircuitCompanion/run-display.sh <<'EOF'
#!/bin/sh
cd "$(dirname "$0")"
until "$HOME/circuit-env/bin/python" circuit_display.py --fullscreen >>"$HOME/circuit-display.log" 2>&1; do
    sleep 2
done
EOF
chmod +x ~/CircuitCompanion/run-display.sh
```

```bash
mkdir -p ~/.config/autostart && cat > ~/.config/autostart/circuit-display.desktop <<EOF
[Desktop Entry]
Type=Application
Name=CircuitCompanion
Exec=$HOME/CircuitCompanion/run-display.sh
EOF
```

Reboot to test it:

```bash
sudo reboot
```

The Circuit doesn't need to be on at boot. The app shows "Plug in the Circuit;
retrying" and reconnects on its own every 2 s.

Logs:

```bash
tail -f ~/circuit-display.log
```

After changing the code, press Esc and start the script again, or reboot.

`run-display.sh` is created on the Pi and isn't in the repo. If it proves
itself on the hardware, it's worth committing.

## 9. Pi 3 only: check the load

`Renderer.draw()` redraws the whole screen every frame. At the original
60 fps, a Pi 3 couldn't keep up: `python` ran at 75–100% of a core (measured
2026-12-11). Rendering is now cached and the loop runs at 30 fps (`FPS`),
which brought the macro view down to about 40% of a core. With the app
running, run:

```bash
top -b -n 1 | head -15
```

Python still using most of a core, or knob rings that lag your hand, means
more work is needed. That's a code change, and the options are recorded in
`CLAUDE.md`. To check whether the Pi is slowing itself down for heat or low
voltage:

```bash
vcgencmd measure_temp; vcgencmd get_throttled
```

`throttled=0x0` means it hasn't. On a Pi 4 this step is unlikely to show
anything.

## Open decision: power-off safety

In the studio, the Pi will most likely be switched off at the wall rather than
shut down properly. ext4 usually survives that, but not always, and a desktop
image writes to the card more often than Lite would. There are two options:

- **Leave the card writable** (the default). `library.json` survives reboots,
  but each hard power-off carries a small risk of corrupting the card. That risk
  goes away if you shut down from the desktop or with `sudo poweroff` first. A
  shutdown could also become a long-press on one of the Phase C buttons.
- **Turn on the overlay filesystem.** Run `sudo raspi-config` → Performance
  Options → Overlay File System. The card becomes effectively read-only and
  pulling the power is safe. The cost is bigger with a desktop: every write
  goes to RAM and is lost on reboot. That includes `library.json`, desktop
  settings and anything installed, so each power-up starts with an empty
  library. Any change to the Pi needs the overlay turned off first. Fixing the
  library part means a code change to store `library.json` somewhere writable.

A reasonable path is to leave the card writable while the build is still
changing, and decide once it's finished. Either way, once the card works, back
it up from the Mac with `dd` (Imager writes cards but doesn't read them back).
