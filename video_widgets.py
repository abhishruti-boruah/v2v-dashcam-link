"""Common controls and formatting for the dashcam player."""

import socket
import tkinter as tk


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
