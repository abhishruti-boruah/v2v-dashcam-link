"""Exchange warnings from two or three real recordings, including locally imported videos."""

from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import ExitStack
from ipaddress import IPv4Address
from pathlib import Path
import sys
from threading import Event
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
from PIL import Image, ImageTk

APP_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
sys.path[:0] = [str(APP_DIR / folder) for folder in ("02_Perception", "04_V2V_Communication", "05_Agentic_Reasoning")]

from video_clips import CLIPS, CameraPlayback, prepare_clip, project_videos, recording_sets
from video_hazards import DESCRIPTIONS, HAZARDS
from video_peer import PORT, VideoPeer
from video_review import alert_rows, export_rows, observation_rows, preview_frame
from video_relevance import ROAD_CONTEXTS, pair_sender_direction
from video_fleet import FleetPeer, VideoRoom
from fleet_ui import FleetPanel, FleetSetup, combo
from video_widgets import (AMBER, BACKGROUND, FONT, GREEN, INACTIVE, MUTED, PANEL, TEXT,
                           button, class_counts, clock_text, label, local_addresses, short_name)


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
        self.driver = label(card, "", 16, MUTED, True)
        self.driver.configure(padx=10, pady=5, height=3, wraplength=max(380, width - 42), justify="left")
        self.driver.pack(fill="x", padx=10, pady=(6, 0))
        self.outgoing = self.alert_row(card, f"V{link.vehicle}  →  V{link.peer_id}", GREEN)
        tk.Frame(card, bg=INACTIVE, height=1).pack(fill="x", padx=14)
        self.incoming = self.alert_row(card, f"V{link.peer_id}  →  V{link.vehicle}", MUTED)

    def alert_row(self, card, direction, color):
        row = tk.Frame(card, bg=PANEL)
        row.pack(fill="x", padx=14, pady=7)
        label(row, direction, 16, color, True).pack(side="left", padx=(0, 16))
        details = tk.Frame(row, bg=PANEL)
        details.pack(side="left")
        title = label(details, "", 16, TEXT, True)
        title.pack(anchor="w")
        detail = label(details, "", 14, MUTED)
        detail.configure(wraplength=max(325, self.width - 125), justify="left")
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

        active = link.driver_warning
        state = (link.session, link.round, link.connected, len(link.sent), len(link.received), len(link.delivered),
                 len(link.pending), active["message_id"] if active else None)
        if self.display_state == state:
            return
        self.display_state = state
        if active:
            decision = link.agent.decisions[active["message_id"]]
            self.driver.configure(bg=AMBER, fg=BACKGROUND, text=(
                f"V{link.vehicle} driver · WARN · {DESCRIPTIONS[active['hazard_type']]}\n"
                f"From V{link.peer_id} · {pair_sender_direction(decision.context, link.peer_id)}\n"
                f"{decision.driver_advisory}"
            ))
        else:
            if link.agent.context == "UNKNOWN":
                info = "Review only · Select who follows whom in Setup"
            else:
                info = "No active peer warning"
                last = next((p for p in reversed(link.received.values())
                             if link.agent.decisions[p["message_id"]].action == "WARN"), None)
                if last and link.connected:
                    info += (f"\nLast warning at {last['video_time_s']:.2f} s · "
                             f"{DESCRIPTIONS[last['hazard_type']]} from V{link.peer_id} · Expired")
            self.driver.configure(bg=INACTIVE, fg=MUTED, text=f"V{link.vehicle} driver · {info}")
        self.update_alert(self.outgoing, link.sent, True)
        self.update_alert(self.incoming, link.received, False)

    def update_alert(self, widgets, events, outgoing):
        title, detail, totals = widgets
        # Delivery totals count packets. Class totals count distinct hazards.
        tracks = {p["event_id"]: p["hazard_type"] for p in events.values()}
        counts = Counter(tracks.values())
        totals.configure(text=class_counts({group: counts[hazard] for group, hazard in HAZARDS.items()}))
        if not events:
            title.configure(text="No reports sent" if outgoing else "No reports received")
            detail.configure(text="From this camera" if outgoing else "From the other camera")
            return
        latest = max(reversed(events.values()), key=lambda p: p["frame"])
        name = f"{DESCRIPTIONS[latest['hazard_type']]}  #{latest['track_id']}"
        if latest.get("is_update"):
            name += "  ·  Update"
        if outgoing:
            status = "Sent"
            if latest["message_id"] in self.link.delivered:
                status = "Delivered"
            elif latest["message_id"] not in self.link.pending:
                status = "Delivery unconfirmed"
        else:
            decision = self.link.agent.decisions[latest["message_id"]]
            title.configure(text=f"Received   ·   {name}   ·   {latest['video_time_s']:.2f} s")
            origin = pair_sender_direction(decision.context, latest["sender"])
            detail.configure(text=f"From V{latest['sender']} · {origin}\n"
                                  f"V{self.link.vehicle} last decision   ·   {decision.action}   ·   {decision.reason}")
            return
        title.configure(text=f"{status}   ·   {name}")
        total = f"{len(self.link.delivered)}/{len(events)} delivered"
        if status == "Delivered":
            total += f"   ·   ACK {self.link.delivery[latest['message_id']].ack_ms:.0f} ms"
            decision = self.link.peer_decisions.get(latest["message_id"])
            if decision:
                total += f"   ·   V{self.link.peer_id} chose {decision.action}"
        detail.configure(text=f"Frame {latest['frame']}   ·   {latest['video_time_s']:.2f} s   ·   {total}")


class ReviewWindow:
    """Snapshot of live decisions. The UDP loop continues while this window is open."""

    def __init__(self, app):
        self.links = app.links
        self.local = {link.vehicle: link.camera.clip for link in self.links}
        self.window = win = tk.Toplevel(app.root, bg=BACKGROUND)
        win.title("Dashcam link  ·  Session review")
        win.transient(app.root)
        win.bind("<Escape>", lambda _: win.destroy())
        width, height = min(1120, app.screen_width - 50), min(635, app.screen_height - 100)
        win.geometry(f"{width}x{height}+{(app.screen_width-width)//2}+{(app.screen_height-height)//2}")
        win.minsize(min(width, 850), min(height, 475))
        top = tk.Frame(win, bg=BACKGROUND)
        top.pack(fill="x", padx=20, pady=(16, 9))
        label(top, "Session review", 24, TEXT, True).pack(side="left")
        self.save = button(top, "Export CSV", self.export, True)
        self.save.pack(side="right")
        button(top, "Refresh", self.refresh).pack(side="right", padx=8)
        self.summary = label(win, "", 15, MUTED)
        self.summary.pack(anchor="w", padx=20)
        tabs = tk.Frame(win, bg=BACKGROUND)
        tabs.pack(fill="x", padx=20, pady=(15, 8))
        self.alerts = button(tabs, "Alert history", lambda: self.show(True))
        self.alerts.pack(side="left")
        self.objects = button(tabs, "In view", lambda: self.show(False))
        self.objects.pack(side="left", padx=6)
        self.note = label(win, "", 14, MUTED)
        self.note.pack(side="bottom", anchor="w", padx=20, pady=12)
        body = tk.Frame(win, bg=BACKGROUND)
        body.pack(fill="both", expand=True, padx=20)
        self.panel_width = min(390, width // 3)
        self.panel = tk.Frame(body, bg=PANEL, width=self.panel_width)
        self.panel.pack(side="right", fill="y", padx=(12, 0))
        self.panel.pack_propagate(False)
        self.heading = label(self.panel, "", 18, TEXT, True)
        self.heading.pack(anchor="w", padx=14, pady=(12, 6))
        self.photo = label(self.panel, "", 15, MUTED)
        self.photo.pack(anchor="center", pady=4)
        self.reason = label(self.panel, "", 16, TEXT, True)
        self.reason.pack(anchor="w", padx=14, pady=(10, 5))
        self.details = label(self.panel, "", 14, MUTED)
        self.details.pack(anchor="w", padx=14)
        for widget in (self.reason, self.details, self.photo, self.heading):
            widget.configure(wraplength=self.panel_width - 30, justify="left")
        style = ttk.Style(win)
        style.theme_use("clam")
        style.configure("Review.Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                        borderwidth=0, rowheight=32, font=(FONT, -14))
        style.configure("Review.Treeview.Heading", background=INACTIVE, foreground=TEXT,
                        relief="flat", font=(FONT, -14, "bold"), padding=6)
        style.map("Review.Treeview", background=[("selected", GREEN)], foreground=[("selected", BACKGROUND)])
        style.map("Review.Treeview.Heading", background=[("active", INACTIVE)])
        self.tree = ttk.Treeview(body, columns=("time", "direction", "object", "score", "state", "agent"),
                                 show="headings", selectmode="browse", style="Review.Treeview")
        for col, title, size in zip(self.tree["columns"], ("Time", "Route", "Object", "Score", "Delivery", "Agent"),
                                    (68, 85, 162, 64, 110, 95)):
            self.tree.heading(col, text=title)
            self.tree.column(col, width=size, minwidth=58, anchor="center")
        scroll = ttk.Scrollbar(body, command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.inspect)
        self.panel.bind("<Configure>", self.resize_preview)
        self.render_timer = None
        self.history = True
        win.update_idletasks()
        self.refresh()
        win.focus_set()

    def refresh(self):
        self.events = alert_rows(self.links)
        self.observations = observation_rows(self.links)
        counts = Counter(row["status"] for row in self.events)
        warnings = sum(row["receiver_action"] == "WARN" for row in self.events)
        frames = "    ".join(f"V{link.vehicle} frame {link.camera.frame}" for link in self.links)
        incoming = f"{counts['Received']} incoming    " if counts['Received'] else ""
        merged = sum(row["receiver_action"] == "MERGED" for row in self.events)
        self.summary.configure(text=f"{frames}     ·     {incoming}{counts['Delivered']} delivered    "
                               f"{counts['Pending']} pending    {counts['Unconfirmed']} unconfirmed"
                               f"     ·     {warnings} driver warning{'s' if warnings != 1 else ''}"
                               + (f"    {merged} merged" if merged else ""))
        if not self.events:
            self.history = False
        self.show(self.history)

    def show(self, history):
        self.history = history
        self.rows = self.events if history else self.observations
        for active, tab, name, data in ((history, self.alerts, "Alert history", self.events),
                                        (not history, self.objects, "In view", self.observations)):
            tab.configure(text=f"{name}   {len(data)}", bg=GREEN if active else INACTIVE, fg=BACKGROUND if active else TEXT)
        self.tree.heading("direction", text="Route" if history else "Camera")
        self.tree.heading("state", text="Delivery" if history else "Status")
        self.tree.configure(displaycolumns="#all" if history else ("time", "direction", "object", "score", "state"))
        self.tree.delete(*self.tree.get_children())
        for i, row in enumerate(self.rows):
            direction = f"V{row['sender']}"
            if history:
                direction += f" → V{row['receiver']}"
            name = f"{row['object_type']} #{row['track_id']}"
            if row.get("is_update"):
                name += " · Update"
            self.tree.insert("", "end", iid=str(i), values=(
                f"{row['video_time_s']:.2f} s", direction, name,
                f"{row['confidence']:.1%}", row["status"], row.get("receiver_action") or "—",
            ))
        self.save.configure(state="normal" if self.rows else "disabled")
        self.note.configure(text="Select a row to see why. Dashed lines show the usual forward area. Refresh updates this snapshot. Esc closes review.")
        if self.rows:
            self.tree.selection_set("0")
        else:
            self.heading.configure(text="No alerts yet" if history else "No objects in this frame")
            self.photo.configure(image="", text="")
            self.reason.configure(text="")
            self.details.configure(text="")

    def resize_preview(self, _):
        if self.render_timer is not None:
            self.window.after_cancel(self.render_timer)
        self.render_timer = self.window.after(100, self.render_selection)

    def render_selection(self):
        self.render_timer = None
        self.inspect()

    def inspect(self, _=None):
        selected = self.tree.selection()
        if not selected or self.panel.winfo_height() < 70:
            return
        row = self.rows[int(selected[0])]
        self.heading.configure(text=f"V{row['sender']}   ·   Frame {row['frame']}   ·   {row['object_type']} #{row['track_id']}")
        decision = row.get("receiver_action")
        explanation = f"V{row['receiver']}   ·   {decision}   ·   {row['receiver_reason']}" if decision else row["reason"]
        if row.get("driver_advisory"):
            explanation += f"\nSuggested action · {row['driver_advisory']}"
        self.reason.configure(text=explanation)
        clip = self.local.get(row["sender"])
        if clip and clip.key == row["clip"]:
            try:
                reserve = (250 if decision else 185) + (42 if row.get("driver_advisory") else 0)
                image = preview_frame(clip, row, self.panel_width - 20, max(55, self.panel.winfo_height() - reserve))
                self.preview = ImageTk.PhotoImage(Image.fromarray(image))
                self.photo.configure(image=self.preview, text="")
            except (OSError, ValueError, cv2.error):
                self.photo.configure(image="", text="Frame unavailable")
        else:
            self.photo.configure(image="", text="The video stays on the other laptop.")
        lines = []
        if decision:
            lines.append(f"From V{row['sender']} · {row['sender_direction']}")
            if row["road_context"] == "SIMULATED":
                lines.append(f"Demo   ·   Road {row['road']}   ·   Lane {row['lane']}   ·   {row['hazard_m']} m")
                lines.append(f"{row['sources']}   ·   Hazard position {row['distance_ahead_m']:+.1f} m")
            else:
                lines.append(f"Demo   ·   {ROAD_CONTEXTS[row['road_context']]}")
            lines.append(f"Sender   ·   {row['reason']}")
            lines.append(f"Age bound at receipt   {row['age_bound_ms']} ms")
        if row.get("attempts"):
            lines.append(f"Send attempts   {row['attempts']}")
            if row["ack_ms"] != "":
                lines[-1] += f"     ·     ACK {row['ack_ms']:.1f} ms"
            elif row["status"] == "Unconfirmed":
                lines.append("No acknowledgment arrived in time.")
        if clip:
            lines.append(short_name(clip.title, 33))
        self.details.configure(text="\n".join(lines))

    def export(self):
        name = "alert-history" if self.history else "in-view"
        path = filedialog.asksaveasfilename(parent=self.window, title="Export review",
                                            initialfile=f"{name}.csv", defaultextension=".csv",
                                            filetypes=[("CSV spreadsheet", "*.csv")])
        if path:
            try:
                export_rows(path, self.rows)
                self.note.configure(text=f"Saved {len(self.rows)} rows to {Path(path).name}")
            except OSError as error:
                messagebox.showerror("Export review", str(error), parent=self.window)


class VideoLinkApp:
    def __init__(self, root):
        self.root = root
        root.title("V2V  •  Dashcam link  ·  2 or 3 vehicles")
        root.configure(bg=BACKGROUND)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<space>", self.toggle_key)
        root.bind("<Escape>", self.escape)
        self.video_folder = APP_DIR / "Videos"
        self.extra_videos = []
        self.cancel_scan = Event()
        self.scan = None
        self.mode = 0
        self.selected = {1: "pothole", 2: "pedestrian", 3: "vehicle"}
        self.fleet = False
        self.group = FleetSetup(self)
        self.room = None
        self.address = tk.StringVar()
        self.road_choice = tk.StringVar(value=ROAD_CONTEXTS["UNKNOWN"])
        self.links = []
        self.resources = ExitStack()
        self.timer = None
        self.screen_width = root.winfo_screenwidth()
        self.screen_height = root.winfo_screenheight()
        self.thumbnails = preview_images(min(222, max(132, (self.screen_height - 625) * 8 // 9)))
        self.setup()

    def clear(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        self.resources.close()
        self.room = None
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
        body.pack(padx=26, pady=12)
        header = tk.Frame(body, bg=BACKGROUND)
        header.pack(fill="x")
        label(header, "Dashcam link", 29, TEXT, True).pack(side="left")
        for n in (3, 2):
            tab = button(header, f"{n} vehicles", lambda count=n: self.set_count(count),
                         primary=self.fleet == (n == 3))
            tab.configure(padx=12, pady=6)
            tab.pack(side="right", padx=2)
        label(body, "New videos are scanned for vehicles, pedestrians and potholes on start.", 15, MUTED).pack(anchor="w", pady=(2, 8))
        if self.fleet:
            self.group.draw(body)
            return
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

    def set_count(self, count):
        self.fleet = count == 3
        self.setup()

    def choose_mode(self, mode):
        self.mode = mode
        for index, tab in enumerate(self.tabs):
            tab.configure(bg=GREEN if index == mode else INACTIVE, fg=BACKGROUND if index == mode else TEXT)
        for child in self.form.winfo_children():
            child.destroy()
        self.draw_pickers(self.form)
        context = tk.Frame(self.form, bg=BACKGROUND)
        context.pack(fill="x", padx=3, pady=(13, 0))
        label(context, "Road context (demo)" if not mode else "This laptop’s context (demo)",
              15, TEXT, True).pack(side="left", padx=(0, 10))
        ttk.Combobox(context, textvariable=self.road_choice, state="readonly", width=26,
                     values=list(ROAD_CONTEXTS.values()), font=(FONT, -15)).pack(side="left", fill="x", expand=True)
        label(self.form, "Choose who follows whom to test warnings. Unknown disables driver warnings.",
              14, MUTED).pack(anchor="w", padx=3, pady=(4, 0))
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

    @property
    def local_vehicles(self):
        if self.fleet:
            return self.group.local
        return (self.mode,) if self.mode else (1, 2)

    def draw_pickers(self, parent):
        paths = project_videos(self.video_folder)
        self.sets = recording_sets(self.video_folder, paths, 3 if self.fleet else 2)
        self.options = list(CLIPS) + paths
        self.set_picker = None
        if self.sets:
            header = tk.Frame(parent, bg=BACKGROUND)
            header.pack(fill="x", padx=3, pady=(3, 6))
            label(header, "Video set", 16, GREEN, True).pack(side="left", padx=(0, 15))
            self.set_picker = combo(header, None, ["Individual videos", *self.sets], 31, self.choose_set)
            self.set_picker.pack(side="left", fill="x", expand=True)
        self.pickers = {}
        self.choices = {}
        used = set()
        for vehicle in self.local_vehicles:
            if self.selected[vehicle] in used:
                self.selected[vehicle] = next(key for key in CLIPS if key not in used)
            used.add(self.selected[vehicle])
            header = tk.Frame(parent, bg=BACKGROUND)
            header.pack(fill="x", padx=3, pady=3)
            label(header, f"Vehicle {vehicle}", 16, TEXT, True).pack(side="left", padx=(0, 15))
            picker = combo(header, None, [], 38)
            picker.bind("<<ComboboxSelected>>", lambda _, v=vehicle, p=picker:
                        self.choose_clip(v, self.options[p.current()]))
            picker.pack(side="left", fill="x", expand=True, padx=(0, 9))
            self.pickers[vehicle] = picker
            choose = button(header, "Choose video…", lambda v=vehicle: self.browse(v))
            choose.configure(pady=4, padx=12)
            choose.pack(side="right")
            if not self.fleet:
                row = tk.Frame(parent, bg=BACKGROUND)
                row.pack(fill="x")
                for kind, image in self.thumbnails.items():
                    choice = button(row, CLIPS[kind].title, lambda v=vehicle, k=kind: self.choose_clip(v, k))
                    choice.configure(image=image, compound="top", padx=3, pady=4)
                    choice.pack(side="left", fill="x", expand=True, padx=3)
                    self.choices[vehicle, kind] = choice
        self.refresh_choices()

    def choose_set(self, _=None):
        paths = self.sets.get(self.set_picker.get())
        if paths:
            # On a guest laptop only the cameras assigned to this role are local.
            for v in self.local_vehicles:
                self.selected[v] = paths[v]
            self.refresh_choices()

    def choose_clip(self, vehicle, kind):
        for other in self.local_vehicles:
            if vehicle != other and self.selected[other] == kind:
                self.selected[other] = self.selected[vehicle]
        self.selected[vehicle] = kind
        self.refresh_choices()

    def refresh_choices(self):
        for item in self.extra_videos + list(self.selected.values()):
            if item not in self.options:
                self.options.append(item)
        names = []
        for item in self.options:
            if item in CLIPS:
                name = CLIPS[item].title
            elif item.is_relative_to(self.video_folder):
                name = item.relative_to(self.video_folder).as_posix()
                if item.parent == self.video_folder:
                    name = "Videos / " + name
            else:
                name = f"{item.parent.name}/{item.name}"
            names.append(name)
        for v, picker in self.pickers.items():
            picker.configure(values=names)
            picker.current(self.options.index(self.selected[v]))
        if self.set_picker:
            active = next((name for name, paths in self.sets.items()
                           if all(paths[v] == self.selected[v] for v in self.local_vehicles)), None)
            self.set_picker.set(active or "Individual videos")
        for (vehicle, kind), choice in self.choices.items():
            selected = self.selected[vehicle] == kind
            choice.configure(bg=GREEN if selected else INACTIVE, fg=BACKGROUND if selected else TEXT)

    def browse(self, vehicle):
        path = filedialog.askopenfilename(parent=self.root, title=f"Choose Vehicle {vehicle} recording",
                                          filetypes=[("Videos", "*.mp4 *.avi *.mkv *.mov *.m4v *.webm"), ("All files", "*.*")])
        if path:
            path = Path(path).resolve()
            if path not in self.extra_videos:
                self.extra_videos.append(path)
            self.choose_clip(vehicle, path)

    def scan_videos(self, inputs, ready):
        """Scan sequentially off the UI thread before opening any cameras or sockets."""
        self.clear()
        body = tk.Frame(self.root, bg=BACKGROUND)
        body.pack(padx=28, pady=25)
        heading = label(body, "Preparing recordings…", 21, TEXT, True)
        heading.pack(anchor="w")
        label(body, "Checking every frame for vehicles, pedestrians and potholes.", 15, MUTED).pack(anchor="w", pady=10)
        bar = ttk.Progressbar(body, length=480)
        bar.pack(fill="x", pady=5)
        status = label(body, "Checking saved detections…", 15, GREEN)
        status.pack(anchor="w")
        button(body, "Cancel", self.cancel_scan.set).pack(anchor="e", pady=(10, 0))
        self.center()
        self.cancel_scan.clear()
        self.progress = None
        cache = APP_DIR / "03_Detection_Reports" / "ImportedVideos"

        def scan():
            clips = {}
            for i, (v, item) in enumerate(inputs.items(), 1):
                if item in CLIPS:
                    clips[v] = CLIPS[item]
                    continue

                def progress(frame, count):
                    if self.cancel_scan.is_set():
                        raise CancelledError()
                    self.progress = (i, v, item.name, frame, count)

                progress(0, 0)
                clips[v] = prepare_clip(item, cache, progress)
            return clips

        worker = ThreadPoolExecutor(max_workers=1)
        self.scan = worker.submit(scan)
        worker.shutdown(wait=False)

        def poll():
            if not self.scan.done():
                if self.progress:
                    i, v, name, frame, count = self.progress
                    heading.configure(text=f"{i}/{len(inputs)}   ·   V{v}   /   {short_name(name, 29)}")
                    bar.configure(value=frame, maximum=count or 1)
                    status.configure(text=f"Analyzing frame {frame} of {count}   ·   {frame / count:.0%}"
                                     if count else "Checking saved detections…")
                if self.cancel_scan.is_set():
                    status.configure(text="Cancelling…")
                self.timer = self.root.after(100, poll)
                return
            future, self.scan = self.scan, None
            self.timer = None
            if self.cancel_scan.is_set():
                self.setup()
                return
            try:
                clips = future.result()
            except (OSError, ValueError, cv2.error) as error:
                self.fail(error)
                return
            ready(clips)

        poll()

    def start(self):
        try:
            host = None
            local = self.local_vehicles
            if 1 not in local:
                address = IPv4Address(self.address.get().strip())
                if address.is_unspecified or address.is_multicast or str(address) == "255.255.255.255":
                    raise ValueError("Enter the IPv4 address shown on Vehicle 1.")
                host = (str(address), PORT)
            plan = self.group.plan() if self.fleet and 1 in local else None
            inputs = {v: self.selected[v] for v in local}
            if any(item not in CLIPS for item in inputs.values()):
                self.scan_videos(inputs, lambda clips: self.open_session(clips, host, plan))
            else:
                self.open_session({v: CLIPS[item] for v, item in inputs.items()}, host, plan)
        except (OSError, ValueError, cv2.error) as error:
            self.fail(error)

    def open_session(self, clips, host, plan):
        try:
            if len({clip.key for clip in clips.values()}) != len(clips):
                raise ValueError("Two cameras selected the same recording. Choose a different video for each.")
            self.clear()
            logs = APP_DIR / "03_Detection_Reports" / "VideoLink"
            logs.mkdir(parents=True, exist_ok=True)
            if plan is not None:
                self.room = VideoRoom(plan, **({} if len(clips) == 3 else {"bind": "0.0.0.0", "port": PORT}))
                self.resources.callback(self.room.close)
                host = ("127.0.0.1", self.room.connection.getsockname()[1])
            for vehicle, clip in clips.items():
                camera = CameraPlayback(clip)
                self.resources.callback(camera.close)
                if self.fleet:
                    link = FleetPeer(vehicle, camera, logs / f"fleet-{vehicle}.jsonl", host)
                else:
                    context = next(key for key, name in ROAD_CONTEXTS.items() if name == self.road_choice.get())
                    options = {} if self.mode else {"bind": "127.0.0.1", "port": 0}
                    link = VideoPeer(vehicle, camera, logs / f"vehicle-{vehicle}.jsonl", host=host,
                                     road_context=context, **options)
                    host = link.connection.getsockname()
                self.resources.callback(link.close)
                self.links.append(link)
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
        if self.links[0].vehicle == 1:
            self.action.pack(side="right")
        button(top, "Review", self.review).pack(side="right", padx=7)
        middle = tk.Frame(self.root, bg=BACKGROUND)
        middle.pack(padx=12)
        max_width = min((self.screen_height - 526) * 16 // 9, (self.screen_width - 90) // len(self.links))
        width = min(760 if not self.mode else 1040, max_width)
        panel = CameraPanel
        if self.fleet:
            panel = FleetPanel
            width = min(990, max(310, (self.screen_height - 570) * 16 // 9),
                        (self.screen_width - 86) // len(self.links))
        self.panels = [panel(middle, link, width) for link in self.links]
        self.status = label(self.root, "", 15, MUTED)
        self.status.pack(anchor="w", padx=22, pady=14)
        self.autoplay = len(self.links) == 3 if self.fleet else self.mode == 0
        self.tick()
        self.center()

    def toggle_key(self, event):
        if self.links and self.links[0].vehicle == 1 and not isinstance(event.widget, tk.Button):
            self.play_pause()

    def review(self):
        if hasattr(self, "review_window") and self.review_window.window.winfo_exists():
            self.review_window.window.lift()
            self.review_window.refresh()
            return
        host = self.room or self.links[0]
        if self.links[0].vehicle == 1 and host.playing:
            host.control(False)
        self.review_window = ReviewWindow(self)

    def play_pause(self):
        link = self.room or self.links[0]
        link.control(not link.playing, replay=link.position >= link.duration)

    def fleet_status(self):
        link = self.links[0]
        if self.autoplay and all(len(peer.members) == 3 and peer.connected for peer in self.links):
            self.autoplay = False
            self.room.control(True)
        members = " ↔ ".join(f"V{n}" for n in sorted(link.members))
        connected = link.connected
        text = f"{members}   ·   Connected" if connected else "Waiting for another vehicle"
        self.connection_label.configure(text=text, fg=GREEN if connected else AMBER)
        problem = next((p.problem for p in self.links if p.problem), "")
        if self.room:
            hint = "Space to play or pause"
            if len(self.links) < 3:
                hint = f"Host   {self.group.host_address}    ·    Play with 2 or 3 vehicles"
            action = "Pause" if self.room.playing else "Play"
            if self.room.position >= self.room.duration:
                action = "Replay"
            self.action.configure(text=action, state="normal" if self.room.connected else "disabled")
        else:
            hint = "V1 controls playback" if connected else "Waiting for V1. Check the host’s Wi-Fi address."
        self.status.configure(text=problem or f"{hint}    ·    Simulated positions    ·    Review for details",
                              fg=AMBER if problem else MUTED)

    def tick(self):
        self.timer = None
        try:
            if self.room:
                self.room.update()
            for panel in self.panels:
                panel.link.update()
                panel.update()
            if self.fleet:
                self.fleet_status()
                self.timer = self.root.after(12, self.tick)
                return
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
            hint = f"{controls}     ·     {context}     ·     Demo   /   {ROAD_CONTEXTS[link.agent.context]}"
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
