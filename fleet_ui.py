"""Setup and live dashboard for the three-camera video link."""

import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageTk

from fleet_road import DEFAULT_PRESET, PRESETS, VEHICLES, RoadPlan, Route
from video_hazards import DESCRIPTIONS
from video_clips import CLIPS
from video_widgets import (AMBER, BACKGROUND, FONT, GREEN, INACTIVE, MUTED, PANEL, TEXT,
                           button, class_counts, clock_text, label, local_addresses, short_name)

DIRECTIONS = {"North": 0, "East": 90, "South": 180, "West": 270}
ROLES = {
    "One laptop   ·   V1 + V2 + V3": (1, 2, 3),
    "Host   ·   V1": (1,),
    "Host   ·   V1 + V2": (1, 2),
    "Join   ·   V2": (2,),
    "Join   ·   V3": (3,),
    "Join   ·   V2 + V3": (2, 3),
}


def combo(parent, variable, choices, width, callback=None):
    widget = ttk.Combobox(parent, textvariable=variable, values=list(choices), state="readonly",
                          width=width, font=(FONT, -15))
    if callback:
        widget.bind("<<ComboboxSelected>>", callback)
    return widget


class FleetSetup:
    """Keep host inputs across video scans, playback and role changes."""

    def __init__(self, app, video_folder):
        self.app = app
        self.video_folder = video_folder
        self.role = tk.StringVar(value=next(iter(ROLES)))
        self.preset = tk.StringVar(value=DEFAULT_PRESET)
        self.rows = {v: [tk.StringVar() for _ in range(7)] for v in VEHICLES}
        self.radius = tk.StringVar()
        self.crossing = tk.BooleanVar()
        self.match = tk.BooleanVar()
        self.apply_preset()

    @property
    def local(self):
        return ROLES[self.role.get()]

    def apply_preset(self, _=None):
        plan = PRESETS[self.preset.get()]
        self.radius.set(str(plan.radius))
        self.crossing.set(plan.crossing)
        self.match.set(plan.match)
        for v, fields in self.rows.items():
            r = plan.route(v)
            heading = next((name for name, value in DIRECTIONS.items() if value == r.bearing), str(r.bearing))
            for var, value in zip(fields, [r.road, r.lane, heading,
                                           r.start, r.speed, r.sight, r.brake_at if r.brake_at >= 0 else ""]):
                var.set(str(value))

    def plan(self):
        routes = []
        for fields in self.rows.values():
            road, lane, direction, position, speed, sight, brake = [var.get().strip() for var in fields]
            bearing = DIRECTIONS.get(direction, direction)
            if not str(bearing).isdecimal() or not 0 <= int(bearing) < 360:
                raise ValueError("Select a compass direction or enter a heading from 0 to 359 degrees.")
            bearing = int(bearing)
            routes.append(Route(float(position), float(speed), 1 if bearing < 180 else -1,
                                lane, float(sight), road, float(brake) if brake else -1, bearing % 180))
        return RoadPlan(tuple(routes), float(self.radius.get()), self.crossing.get(), self.match.get())

    def draw(self, body):
        app = self.app
        role = tk.Frame(body, bg=INACTIVE)
        role.pack(fill="x", pady=(0, 8))
        label(role, "Run on this laptop", 15, TEXT, True).pack(side="left", padx=12, pady=10)
        combo(role, self.role, ROLES, 30, lambda _: app.setup()).pack(side="right", padx=12)
        # Keep all local recordings distinct, including after switching from two vehicles.
        used = set()
        self.pickers = {}
        for v in self.local:
            if app.selected[v] in used:
                app.selected[v] = next(k for k in app.clips if k not in used)
            used.add(app.selected[v])
            row = tk.Frame(body, bg=BACKGROUND)
            row.pack(fill="x", pady=3)
            label(row, f"Vehicle {v}", 16, TEXT, True).pack(side="left", padx=(0, 16))
            picker = combo(row, None, [], 39)
            picker.bind("<<ComboboxSelected>>", lambda _, n=v, p=picker: self.select(n, p.current()))
            picker.pack(side="left", fill="x", expand=True, padx=(0, 10))
            self.pickers[v] = picker
            choose = button(row, "Choose video…", lambda n=v: app.browse(n))
            choose.configure(padx=12, pady=4)
            choose.pack(side="right")
        self.refresh()
        if 1 in self.local:
            self.road_form(body)
            if len(self.local) < 3:
                self.host_address = local_addresses()
                label(body, f"V1 host address    {self.host_address}", 15, GREEN, True).pack(anchor="w", pady=6)
            action = "Play all three videos" if len(self.local) == 3 else "Host session"
        else:
            label(body, "V1 host Wi-Fi address", 16, TEXT, True).pack(anchor="w", pady=(18, 5))
            entry = tk.Entry(body, textvariable=app.address, font=(FONT, -17))
            entry.pack(fill="x", ipady=5)
            entry.focus_set()
            label(body, "V1 sets the simulated road and playback time. Your vehicle decides what to warn about.",
                  14, MUTED).pack(anchor="w", pady=10)
            action = "Join session"
        button(body, action, app.start, True).pack(fill="x", pady=(9, 0))
        app.center()

    def select(self, vehicle, index):
        if index < 0:
            return
        item = self.choices[index]
        if item in self.app.clips:
            self.app.choose_clip(vehicle, item)
        else:
            self.app.browse(vehicle, item)

    def refresh(self):
        clips = self.app.clips
        # Offer project videos without running inference until one is selected.
        loaded = {c.path.resolve() for c in clips.values()}
        bundled = {c.path.name for c in CLIPS.values()}
        types = {".mp4", ".avi", ".mkv", ".mov", ".m4v", ".webm"}
        paths = sorted(p for p in self.video_folder.glob("*")
                       if p.suffix.lower() in types and p.is_file() and p.resolve() not in loaded
                       and p.name not in bundled)
        self.choices = list(clips) + paths
        names = [short_name(c.title, 38) for c in clips.values()]
        names.extend(f"Videos / {short_name(p.name, 36)}" for p in paths)
        for v, picker in self.pickers.items():
            picker.configure(values=names)
            picker.current(self.choices.index(self.app.selected[v]))

    def road_form(self, body):
        title = tk.Frame(body, bg=BACKGROUND)
        title.pack(fill="x", pady=(14, 6))
        label(title, "Simulated road", 17, GREEN, True).pack(side="left")
        combo(title, self.preset, PRESETS, 35, self.apply_preset).pack(side="right")
        frame = tk.Frame(body, bg=PANEL)
        frame.pack(fill="x")
        for col, name in enumerate(("", "Road", "Lane", "Heading", "Start (m)", "Speed (m/s)", "Sight (m)", "Brake at (s)")):
            frame.columnconfigure(col, weight=1)
            label(frame, name, 14, MUTED).grid(row=0, column=col, pady=5, padx=5)
        choices = [("A", "B"), ("1", "2", "3"), DIRECTIONS]
        for v, fields in self.rows.items():
            label(frame, f"V{v}", 15, TEXT, True).grid(row=v, column=0, padx=8)
            for col, var in enumerate(fields, 1):
                if col <= 3:
                    widget = combo(frame, var, choices[col - 1], 6 if col == 3 else 3)
                    if col in (2, 3):
                        widget.configure(state="normal")
                else:
                    widget = tk.Entry(frame, textvariable=var, width=7, font=(FONT, -15), justify="center")
                widget.grid(row=v, column=col, sticky="ew", padx=5, pady=(0, 7))
        label(body, "Choose a heading or type 0–359°. Sight sets the report distance ahead. Braking is optional.",
              14, MUTED).pack(anchor="w", pady=(5, 3))
        options = tk.Frame(body, bg=BACKGROUND)
        options.pack(fill="x", pady=3)
        label(options, "Radio range (m)", 14, TEXT, True).pack(side="left", padx=(0, 7))
        tk.Entry(options, textvariable=self.radius, width=6, font=(FONT, -15)).pack(side="left")
        for var, name in ((self.crossing, "Pedestrians affect all lanes"), (self.match, "Match reports")):
            tk.Checkbutton(options, variable=var, text=name, bg=BACKGROUND, fg=TEXT, selectcolor=INACTIVE,
                           activebackground=BACKGROUND, activeforeground=GREEN, font=(FONT, -14)
                           ).pack(side="left", padx=(12, 0))
        label(body, "Demo only   ·   Positions are simulated. The built-in videos show different roads.",
              14, AMBER).pack(anchor="w", pady=3)


class FleetPanel:
    def __init__(self, parent, link, width):
        self.link, self.width = link, width
        self.frame = self.last_state = None
        self.v = link.vehicle
        self.others = [v for v in VEHICLES if v != self.v]
        self.card = tk.Frame(parent, bg=PANEL, width=width, height=width * 9 // 16 + 298)
        self.card.pack(side="left", padx=6, anchor="n")
        self.card.pack_propagate(False)
        header = tk.Frame(self.card, bg=PANEL)
        header.pack(fill="x", padx=10, pady=8)
        label(header, f"V{self.v}   /   {short_name(link.camera.clip.title, max(11, (width - 180) // 9))}",
              16, TEXT, True).pack(side="left")
        self.timestamp = label(header, "", 13, MUTED)
        self.timestamp.pack(side="right")
        self.feed = tk.Label(self.card, bg=PANEL, bd=0, padx=0, pady=0)
        self.feed.pack()
        self.counts = self.line(GREEN, True)
        self.position = self.line(MUTED)
        self.driver = self.line(TEXT, True)
        self.driver.configure(bg=INACTIVE, height=2, padx=7, pady=5, justify="left")
        self.routes = {}
        for outgoing in (True, False):
            self.line(GREEN if outgoing else AMBER, True).configure(
                text="Sent   /   peer decisions" if outgoing else "Received   /   my decisions")
            for other in self.others:
                self.routes[outgoing, other] = self.line(TEXT)

    def line(self, color, bold=False):
        widget = label(self.card, "", 13 if self.width < 390 else 14, color, bold)
        widget.pack(fill="x", padx=10, pady=2)
        return widget

    def update(self):
        link, v = self.link, self.v
        camera = link.camera
        key = link.room_id, link.round, camera.frame
        if camera.image is not None and self.frame != key:
            self.frame = key
            self.photo = ImageTk.PhotoImage(Image.fromarray(camera.annotated_image(self.width)))
            self.feed.configure(image=self.photo)
            self.counts.configure(text=class_counts(camera.counts))
            elapsed = "End" if camera.frame == camera.count else clock_text(link.position)
            self.timestamp.configure(text=f"#{camera.frame}   {elapsed} / {clock_text(camera.duration)}")
        if link.plan:
            r = link.plan.route(v)
            near = [f"V{n}" for n in self.others if n in link.members and link.plan.nearby(v, n, link.position)]
            heading = next((k[0] for k, degree in DIRECTIONS.items() if degree == r.bearing), f"{r.bearing}°")
            self.position.configure(text=f"{r.road}  ·  Lane {r.lane} {heading}  ·  {r.position(link.position):.0f} m"
                                         f"    |    In range   {', '.join(near) or 'None'}")
        active = link.driver_warning
        monitor = None if active else link.driver_monitor
        state = (link.room_id, link.round, link.connected, len(link.sent), len(link.received),
                 len(link.delivered), len(link.pending), active and active["message_id"], monitor and monitor["message_id"],
                 tuple((n, e["track_id"], e["frame"]) for n, e in link.out_of_range.items()))
        if self.last_state == state:
            return
        self.last_state = state
        if active:
            mid = active["message_id"]
            sources = " + ".join(f"V{s}" for s in link.agent.support[mid])
            self.driver.configure(bg=AMBER, fg=BACKGROUND,
                                  text=f"WARN   ·   {DESCRIPTIONS[active['hazard_type']]}   ·   {sources}\n"
                                       f"{link.agent.decisions[mid].driver_advisory}")
        elif monitor:
            decision = link.agent.decisions[monitor["message_id"]]
            self.driver.configure(bg=INACTIVE, fg=TEXT,
                                  text=f"MONITOR   ·   {DESCRIPTIONS[monitor['hazard_type']]}   ·   V{monitor['sender']}\n"
                                       f"{decision.reason}")
        else:
            last = next((p for mid, p in reversed(link.received.items())
                         if link.agent.decisions[mid].action == "WARN"), None)
            msg = f"V{v} driver   ·   No active peer warning"
            if last:
                msg += f"\nExpired   ·   {DESCRIPTIONS[last['hazard_type']]} at {last['video_time_s']:.2f} s"
            self.driver.configure(text=msg, bg=INACTIVE, fg=MUTED)
        for (outgoing, n), line in self.routes.items():
            a, b = (v, n) if outgoing else (n, v)
            events = link.sent if outgoing else link.received
            event = next((p for p in reversed(events.values()) if p["sender"] == a and p["receiver"] == b), None)
            text = f"V{a} → V{b}    "
            skipped = link.out_of_range.get(n) if outgoing else None
            if skipped and (not event or skipped["frame"] > event["frame"]):
                text += f"{skipped['object_type']}   ·   {skipped['video_time_s']:.2f} s   ·   Out of range"
            elif event:
                mid = event["message_id"]
                decision = link.peer_decisions.get(mid) if outgoing else link.agent.decisions[mid]
                result = decision.action if decision else ("Pending" if mid in link.pending else "Unconfirmed")
                if outgoing and mid in link.delivered:
                    result = "ACK " + result
                text += f"{event['object_type']} #{event['track_id']}   ·   {event['video_time_s']:.2f} s   ·   {result}"
            else:
                text += "No reports yet"
            line.configure(text=text, fg=TEXT if event else MUTED)
