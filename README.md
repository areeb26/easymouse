# EasyMouse 🖱️

**One keyboard and mouse for your Linux, Mac and Windows computers.**

Push the mouse off the side of your Linux screen and it appears on your Mac or
PC. Push it back to return. No extra hardware, no account, just Python.

```
   Windows PC   ◀──   Linux (keyboard + mouse)   ──▶   MacBook
```

*(In my video I call it "share km". It is the same app.)*

## The problem

This is my setup: a Windows PC, a Linux laptop and a MacBook. Claude runs on
them, my videos render on one, and my video editing is open on another.

To control all three I needed a separate mouse and keyboard for each, and I kept
getting up and moving from one side to the other.

Apps that share one mouse between computers already existed, but they did not
work properly with my setup. So I built my own, in Python. Now I move my mouse
across and it is on the other computer, and I can type there with the same
keyboard.

If you have a problem like this in your daily work, you can build an app for it
too. And if it solves someone else's problem, you can earn from it.

## What you need

- A **Linux** computer with the keyboard and mouse connected to it
- A **Mac** and/or a **Windows** PC
- A connection between them. **Recommended:**
  [Tailscale](https://tailscale.com/download) on all of them (free for personal
  use), which also encrypts what you type. **It is not required:** see
  [Without Tailscale](#without-tailscale).

## Setup

### Step 1: Linux

```bash
sudo apt install git python3-evdev
sudo usermod -aG input $USER
```

**Log out and log in again**, then:

```bash
git clone https://github.com/areeb26/easymouse.git
cd easymouse
python3 server.py
```

It shows an **address** (like `100.x.y.z`). Get your **token** (a password made
for you) in a second terminal:

```bash
cat ~/.config/easymouse/token
```

Keep the server running.

### Step 2: Mac

Open **Terminal** and run:

```bash
git clone https://github.com/areeb26/easymouse.git
cd easymouse
python3 client.py
```

Type the address, then paste the token (it stays invisible while you paste).

macOS will say input is blocked. Open **System Settings → Privacy & Security →
Accessibility**, turn on **Terminal**, then close Terminal and run it again.
Next time you can just double-click `start.command`.

### Step 3: Windows

1. Install [Python](https://www.python.org/downloads/) and tick **Add python.exe to PATH**.
2. On this page press **Code → Download ZIP**, then extract it.
3. Double-click **`start.bat`**, type the address and paste the token.

## Without Tailscale

EasyMouse also works over your normal home network (same router or Wi-Fi).

1. On the Linux computer, find its local address (usually starts with `192.168.`):

   ```bash
   hostname -I
   ```

2. Start the server with that address:

   ```bash
   python3 server.py --bind 192.168.1.20
   ```

3. On the Mac or PC, type the same address when asked. If it saved an older
   address, delete `.easymouse-server` in your home folder first.

> **Warning:** without Tailscale **nothing is encrypted**. Someone else on the
> same network could read what you type, including passwords, or change it. Only
> do this on a network you trust, never on office, café or shared Wi-Fi.

## Using it

| Do this | To control |
|---|---|
| Push the mouse past the **right** edge, or **Ctrl+Alt+2** | Mac |
| Push the mouse past the **left** edge, or **Ctrl+Alt+3** | PC |
| Push back the other way, or **Ctrl+Alt+1** | Linux |
| **Ctrl+Alt+Esc** | Emergency: back to Linux right now |

Screens arranged differently on your desk? Swap the sides:

```bash
python3 server.py --left mac --right pc
```

### Client options

| Option | What it does |
|---|---|
| `--swap-ctrl-cmd` | Mac: Ctrl+C / Ctrl+V work like Cmd+C / Cmd+V |
| `--speed 1.5` | Faster pointer |
| `--invert-scroll` | Flip the scroll direction |

## Problems?

| Problem | Fix |
|---|---|
| Keyboard stuck on the other computer | Press Ctrl+Alt+Esc, or close the client there |
| Client says `not connected` | Check the server is running, and that both computers are on Tailscale or the same network |
| `server closed the connection` | Wrong token: delete `.easymouse-token` in your home folder and run again |
| Typed the wrong address | Delete `.easymouse-server` in your home folder |
| Server says `Tailscale is not running` | Start Tailscale, or use `--bind` as in [Without Tailscale](#without-tailscale) |
| Server sees no keyboard | You skipped the `input` group step or did not log out |
| Edges do nothing | Your desktop may not support it (GNOME does not). Use the hotkeys |

## Good to know

- **Tested on:** Pop!_OS 24.04 (COSMIC) as server and macOS 15 as client. The
  Windows client has **not been tested on a real PC yet**, so please report problems.
- Edge switching needs a desktop with "layer shell": COSMIC, Sway, Hyprland or KDE.
- No clipboard sharing or file dragging yet.
- Windows programs running as administrator ignore input unless the client is
  also run as administrator. The login screen cannot be controlled.

## Security

- The computers prove to each other that they know the token; it is never sent.
- **The connection itself is not encrypted by EasyMouse. Tailscale does that.**
  You can use `--bind YOUR_LAN_IP` without Tailscale, but then anyone on your
  network could read or change what you type. Do not do this on shared Wi-Fi.
- Being in the `input` group lets any program running as you read your keyboard.
  That is what makes this work on Wayland; only do it on a computer you trust.

## How it works

The server reads your keyboard and mouse from `/dev/input`. When you switch, it
grabs them so Linux stops reacting, and sends each event to the other computer,
which replays it (`SendInput` on Windows, Quartz events on macOS). Screen edges
are detected with an invisible 1px strip on each side.

Run the tests with `python3 -m unittest -v`.

## License

[MIT](LICENSE). Free to use, change and share.
