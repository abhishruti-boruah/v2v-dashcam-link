"""Exchange warnings from two real recordings, including locally imported videos."""

from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import ExitStack
from ipaddress import IPv4Address
from pathlib import Path
import socket
import sys
from threading import Event
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
from PIL import Image, ImageTk

APP_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
sys.path[:0] = [str(APP_DIR / folder) for folder in ("02_Perception", "04_V2V_Communication", "05_Agentic_Reasoning")]

from video_clips import CLIPS, CameraPlayback, prepare_clip
from video_hazards import DESCRIPTIONS, HAZARDS
from video_peer import PORT, VideoPeer


BACKGROUND = "#101820"
PANEL = "#1A2631"
INACTIVE = "#263641"
TEXT = "#F3F6F8"
MUTED = "#B0C0CC"
GREEN = "#68E2BC"
AMBER = "#FFC36D"
FONT = "Segoe UI"


def label(parent, text, size=15, color=TEXT, bold=False):
    return tk.Label(parent, text=text, bg=parent["bg"], fg=color, anchor="w", bd=0,
                    font=(FONT, -size, "bold" if bold else "normal"))


def button(parent, text, command, primary=False):
    return tk.Button(parent, text=text, command=command, cursor="hand2", bd=0, padx=18, pady=9,
                     font=(FONT, -15, "bold"), bg=GREEN if primary else INACTIVE,
                     fg=BACKGROUND if primary else TEXT, activebackground=TEXT, activeforeground=BACKGROUND)


def clock_text(seconds):
    return f"{int(seconds) // 60:02d}:{int(seconds) % 60:02d}"


def short_name(name, limit=28):
    return name if len(name) <= limit else name[:limit - 9] + "…" + name[-8:]


def class_counts(counts):
    return f"Vehicles {counts['vehicle']}    ·    People {counts['pedestrian']}    ·    Potholes {counts['pothole']}"


def local_addresses():
    try:
        addresses = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        addresses = []
    return "   /   ".join(ip for ip in addresses if not ip.startswith(("127.", "169.254."))) or "Check Wi-Fi"


def preview_images(width):
    previews = {}
    for kind, clip in CLIPS.items():
        capture = cv2.VideoCapture(str(clip.path))
        try:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(capture.get(cv2.CAP_PROP_FRAME_COUNT) / 3))
            ok, image = capture.read()
            if not ok:
                raise ValueError(f"Cannot read {clip.path.name}")
            resized = cv2.resize(image, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
            previews[kind] = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)))
        finally:
            capture.release()
    return previews


class CameraPanel:
    def __init__(self, parent, link, width):
        self.link = link
        self.width = width
        self.last_frame = None
        self.display_state = None
        card = tk.Frame(parent, bg=PANEL)
        card.pack(side="left", padx=7, anchor="n")
        header = tk.Frame(card, bg=PANEL)
        header.pack(fill="x", padx=14, pady=10)
        label(header, f"Vehicle {link.vehicle}   /   {short_name(link.camera.clip.title)}", 18, TEXT, True).pack(side="left")
        self.timestamp = label(header, "", 14, MUTED)
        self.timestamp.pack(side="right")
        self.feed = tk.Label(card, bg=PANEL, bd=0, padx=0, pady=0)
        self.feed.pack()
        self.observed = label(card, "", 15, GREEN, True)
        self.observed.pack(anchor="w", padx=14, pady=(7, 0))
        self.outgoing = self.alert_row(card, f"V{link.vehicle}  →  V{link.peer_id}", GREEN)
        tk.Frame(card, bg=INACTIVE, height=1).pack(fill="x", padx=14)
        self.incoming = self.alert_row(card, f"V{link.peer_id}  →  V{link.vehicle}", AMBER)

    @staticmethod
    def alert_row(card, direction, color):
        row = tk.Frame(card, bg=PANEL)
        row.pack(fill="x", padx=14, pady=7)
        label(row, direction, 16, color, True).pack(side="left", padx=(0, 16))
        details = tk.Frame(row, bg=PANEL)
        details.pack(side="left")
        title = label(details, "", 16, TEXT, True)
        title.pack(anchor="w")
        detail = label(details, "", 14, MUTED)
        detail.pack(anchor="w")
        totals = label(details, "", 14, MUTED)
        totals.pack(anchor="w")
        return title, detail, totals

    def update(self):
        link = self.link
        camera = link.camera
        if camera.image is not None and self.last_frame != (link.session, link.round, camera.frame):
            self.last_frame = (link.session, link.round, camera.frame)
            self.photo = ImageTk.PhotoImage(Image.fromarray(camera.annotated_image(self.width)))
            self.feed.configure(image=self.photo)
            self.observed.configure(text="In view    " + class_counts(camera.counts))
            progress = "Finished" if camera.frame == camera.count else clock_text(link.position)
            self.timestamp.configure(text=f"Frame {camera.frame}   ·   {progress}  /  {clock_text(camera.duration)}")

        state = (link.round, len(link.sent), len(link.received), len(link.delivered), len(link.pending))
        if self.display_state == state:
            return
        self.display_state = state
        self.update_alert(self.outgoing, link.sent, True)
        self.update_alert(self.incoming, link.received, False)

    def update_alert(self, widgets, events, outgoing):
        title, detail, totals = widgets
        counts = Counter(packet["hazard_type"] for packet in events.values())
        totals.configure(text=class_counts({group: counts[hazard] for group, hazard in HAZARDS.items()}))
        if not events:
            title.configure(text="No alerts sent" if outgoing else "No alerts received")
            detail.configure(text="From this camera" if outgoing else "From the other camera")
            return
        latest = next(reversed(events.values()))
        if outgoing:
            status = "Sent"
            if latest["message_id"] in self.link.delivered:
                status = "Delivered"
            elif latest["message_id"] not in self.link.pending:
                status = "Delivery unconfirmed"
        else:
            status = "Received"
        title.configure(text=f"{status}   ·   {DESCRIPTIONS[latest['hazard_type']]}  #{latest['track_id']}")
        total = f"{len(self.link.delivered)}/{len(events)} delivered" if outgoing else f"{len(events)} received"
        detail.configure(text=f"Frame {latest['frame']}   ·   {latest['video_time_s']:.2f} s   ·   {total}")


class VideoLinkApp:
    def __init__(self, root):
        self.root = root
        root.title("V2V  •  Dashcam link")
        root.configure(bg=BACKGROUND)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<space>", self.toggle_key)
        root.bind("<Escape>", self.escape)
        self.clips = dict(CLIPS)
        self.cancel_scan = Event()
        self.scan = None
        self.mode = 0
        self.selected = {1: "pothole", 2: "pedestrian"}
        self.address = tk.StringVar()
        self.links = []
        self.resources = ExitStack()
        self.timer = None
        self.screen_width = root.winfo_screenwidth()
        self.screen_height = root.winfo_screenheight()
        self.thumbnails = preview_images(min(222, max(140, (self.screen_height - 460) * 8 // 9)))
        self.setup()

    def clear(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        self.resources.close()
        self.links.clear()
        for child in self.root.winfo_children():
            child.destroy()

    def close(self):
        self.cancel_scan.set()
        self.clear()
        self.root.destroy()

    def escape(self, _):
        if self.scan is not None:
            self.cancel_scan.set()
        elif self.links:
            self.setup()
        else:
            self.close()

    def center(self):
        self.root.update_idletasks()
        x = max(0, (self.screen_width - self.root.winfo_reqwidth()) // 2)
        y = max(0, (self.screen_height - self.root.winfo_reqheight() - 40) // 2)
        self.root.geometry(f"+{x}+{y}")

    def setup(self):
        self.clear()
        body = tk.Frame(self.root, bg=BACKGROUND)
        body.pack(padx=26, pady=22)
        label(body, "Dashcam link", 29, TEXT, True).pack(anchor="w")
        label(body, "Every video checks for vehicles, pedestrians and potholes.", 16, MUTED).pack(anchor="w", pady=(2, 15))
        tabs = tk.Frame(body, bg=BACKGROUND)
        tabs.pack(fill="x", pady=(0, 10))
        self.tabs = []
        for index, text in enumerate(("One laptop", "Vehicle 1  ·  Host", "Vehicle 2  ·  Join")):
            tab = button(tabs, text, lambda mode=index: self.choose_mode(mode))
            tab.pack(side="left", fill="x", expand=True, padx=3)
            self.tabs.append(tab)
        self.form = tk.Frame(body, bg=BACKGROUND)
        self.form.pack(fill="x")
        self.choose_mode(self.mode)

    def choose_mode(self, mode):
        self.mode = mode
        if mode == 0 and self.selected[1] == self.selected[2]:
            self.selected[2] = next(kind for kind in CLIPS if kind != self.selected[1])
        for index, tab in enumerate(self.tabs):
            tab.configure(bg=GREEN if index == mode else INACTIVE, fg=BACKGROUND if index == mode else TEXT)
        for child in self.form.winfo_children():
            child.destroy()
        self.choices = {}
        self.selection_titles = {}
        for vehicle in ([mode] if mode else [1, 2]):
            header = tk.Frame(self.form, bg=BACKGROUND)
            header.pack(fill="x", padx=3, pady=(9, 5))
            self.selection_titles[vehicle] = label(header, "", 16, TEXT, True)
            self.selection_titles[vehicle].pack(side="left")
            choose = button(header, "Choose video…", lambda v=vehicle: self.browse(v))
            choose.configure(pady=4, padx=12)
            choose.pack(side="right")
            row = tk.Frame(self.form, bg=BACKGROUND)
            row.pack(fill="x")
            for kind, image in self.thumbnails.items():
                choice = button(row, CLIPS[kind].title, lambda v=vehicle, k=kind: self.choose_clip(v, k))
                choice.configure(image=image, compound="top", padx=3, pady=4)
                choice.pack(side="left", fill="x", expand=True, padx=3)
                self.choices[vehicle, kind] = choice
        self.refresh_choices()
        if mode == 1:
            self.host_address = local_addresses()
            label(self.form, "Enter this laptop’s Wi-Fi address on Vehicle 2", 16).pack(anchor="w", pady=(20, 3))
            label(self.form, self.host_address, 22, GREEN, True).pack(anchor="w")
        if mode == 2:
            label(self.form, "Vehicle 1 Wi-Fi address", 16).pack(anchor="w", pady=(20, 5))
            entry = tk.Entry(self.form, font=(FONT, -18), textvariable=self.address, bg=PANEL, fg=TEXT,
                             insertbackground=TEXT, relief="flat")
            entry.pack(fill="x", ipady=7)
            entry.focus_set()
        action = ("Play both videos", "Host session", "Join session")[mode]
        button(self.form, action, self.start, True).pack(fill="x", pady=(20, 0))
        self.center()

    def choose_clip(self, vehicle, kind):
        other = 3 - vehicle
        if self.mode == 0 and self.selected[other] == kind:
            self.selected[other] = self.selected[vehicle]
        self.selected[vehicle] = kind
        self.refresh_choices()

    def refresh_choices(self):
        for vehicle, title in self.selection_titles.items():
            clip = self.clips[self.selected[vehicle]]
            title.configure(text=f"Vehicle {vehicle}   /   {short_name(clip.title)}",
                            fg=TEXT if clip.key in CLIPS else GREEN)
        for (vehicle, kind), choice in self.choices.items():
            selected = self.selected[vehicle] == kind
            choice.configure(bg=GREEN if selected else INACTIVE, fg=BACKGROUND if selected else TEXT)

    def browse(self, vehicle):
        path = filedialog.askopenfilename(parent=self.root, title=f"Choose Vehicle {vehicle} recording",
                                          filetypes=[("Videos", "*.mp4 *.avi *.mkv *.mov *.m4v *.webm"), ("All files", "*.*")])
        if not path:
            return
        self.clear()
        body = tk.Frame(self.root, bg=BACKGROUND)
        body.pack(padx=28, pady=25)
        label(body, f"Vehicle {vehicle}   /   {short_name(Path(path).name, 36)}", 21, TEXT, True).pack(anchor="w")
        label(body, "Checking every frame for vehicles, pedestrians and potholes.", 15, MUTED).pack(anchor="w", pady=10)
        bar = ttk.Progressbar(body, length=480)
        bar.pack(fill="x", pady=5)
        status = label(body, "Checking saved detections…", 15, GREEN)
        status.pack(anchor="w")
        button(body, "Cancel", self.cancel_scan.set).pack(anchor="e", pady=(10, 0))
        self.center()
        self.cancel_scan.clear()
        self.progress = None

        def progress(frame, count):
            if self.cancel_scan.is_set():
                raise CancelledError()
            self.progress = (frame, count)

        cache = APP_DIR / "03_Detection_Reports" / "ImportedVideos"
        worker = ThreadPoolExecutor(max_workers=1)
        self.scan = worker.submit(prepare_clip, Path(path), cache, progress)
        worker.shutdown(wait=False)

        def poll():
            if not self.scan.done():
                if self.progress:
                    frame, count = self.progress
                    bar.configure(value=frame, maximum=count)
                    status.configure(text=f"Analyzing frame {frame} of {count}   ·   {frame / count:.0%}")
                if self.cancel_scan.is_set():
                    status.configure(text="Cancelling…")
                self.timer = self.root.after(100, poll)
                return
            future, self.scan = self.scan, None
            self.timer = None
            self.setup()
            if self.cancel_scan.is_set():
                return
            try:
                clip = future.result()
            except (OSError, ValueError, cv2.error) as error:
                messagebox.showerror("Video import", str(error), parent=self.root)
                return
            self.clips[clip.key] = clip
            self.choose_clip(vehicle, clip.key)

        poll()

    def start(self):
        try:
            host = None
            if self.mode == 2:
                address = IPv4Address(self.address.get().strip())
                if address.is_unspecified or address.is_multicast or str(address) == "255.255.255.255":
                    raise ValueError("Enter the IPv4 address shown on Vehicle 1.")
                host = (str(address), PORT)
            self.clear()
            logs = APP_DIR / "03_Detection_Reports" / "VideoLink"
            logs.mkdir(parents=True, exist_ok=True)
            for vehicle in ([self.mode] if self.mode else [1, 2]):
                camera = CameraPlayback(self.clips[self.selected[vehicle]])
                self.resources.callback(camera.close)
                options = {} if self.mode else {"bind": "127.0.0.1", "port": 0}
                link = VideoPeer(vehicle, camera, logs / f"vehicle-{vehicle}.jsonl", host=host, **options)
                self.resources.callback(link.close)
                self.links.append(link)
                host = link.connection.getsockname()
            self.show_feeds()
        except (OSError, ValueError, cv2.error) as error:
            self.fail(error)

    def fail(self, error):
        self.setup()
        messagebox.showerror("Video link", str(error), parent=self.root)

    def show_feeds(self):
        top = tk.Frame(self.root, bg=BACKGROUND)
        top.pack(fill="x", padx=20, pady=14)
        button(top, "‹  Setup", self.setup).pack(side="left")
        self.connection_label = label(top, "", 16, GREEN, True)
        self.connection_label.pack(side="left", padx=14)
        self.action = button(top, "Play", self.play_pause, True)
        if self.mode != 2:
            self.action.pack(side="right")
        middle = tk.Frame(self.root, bg=BACKGROUND)
        middle.pack(padx=12)
        max_width = min((self.screen_height - 427) * 16 // 9, (self.screen_width - 90) // len(self.links))
        width = min(760 if not self.mode else 1040, max_width)
        self.panels = [CameraPanel(middle, link, width) for link in self.links]
        self.status = label(self.root, "", 15, MUTED)
        self.status.pack(anchor="w", padx=22, pady=14)
        self.autoplay = self.mode == 0
        self.tick()
        self.center()

    def toggle_key(self, event):
        if self.links and self.mode != 2 and not isinstance(event.widget, tk.Button):
            self.play_pause()

    def play_pause(self):
        link = self.links[0]
        link.control(not link.playing, replay=link.position >= link.duration)

    def tick(self):
        self.timer = None
        try:
            for panel in self.panels:
                panel.link.update()
                panel.update()
        except (OSError, ValueError, cv2.error) as error:
            self.fail(error)
            return

        link = self.links[0]
        connected = all(peer.connected for peer in self.links)
        if self.autoplay and connected:
            self.autoplay = False
            link.control(True)
        if connected:
            self.connection_label.configure(text="V1  ↔  V2    Connected", fg=GREEN)
            controls = "Vehicle 1 controls playback" if self.mode == 2 else "Space to play or pause"
            peer_title = CLIPS[link.peer_clip].title if link.peer_clip in CLIPS else "Imported recording"
            context = f"V{link.peer_id} video  /  {peer_title}" if self.mode else "Esc for setup"
            hint = f"{controls}     ·     {context}     ·     Alerts refer to the sender’s video."
        else:
            self.connection_label.configure(text=f"Waiting for Vehicle {link.peer_id}", fg=AMBER)
            hint = link.problem or "Connect both laptops to the same Wi-Fi. Use Setup to check the address."
            if self.mode == 1 and not link.problem:
                hint = f"Join from Vehicle 2 using {self.host_address}. Then press Play here."
        action = "Pause" if link.playing else "Play"
        if link.position >= link.duration:
            action = "Replay"
        self.action.configure(text=action, state="normal" if connected else "disabled")
        self.status.configure(text=hint)
        self.timer = self.root.after(12, self.tick)


def main():
    root = tk.Tk()
    try:
        VideoLinkApp(root)
    except (OSError, ValueError, cv2.error) as error:
        messagebox.showerror("Video link", str(error), parent=root)
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
