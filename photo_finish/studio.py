"""Local desktop front end for the same plan/render pipeline as the CLI."""
from __future__ import annotations

from base64 import b64encode
import json
import math
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .director import EditPlan
from .preview import preview_cut
from .project import load_project
from .studio_project import load_document, save_document


def manifest(audio, cameras, slides=None):
    """Serialize local sources without opening or modifying the originals."""
    if not audio or not cameras:
        raise ValueError("Choose a lavalier and at least one camera.")
    data = {"audio": str(audio), "cameras": [
        {"path": str(path), "label": path.name, "role": role,
         "offset_seconds": offset}
        for path, (role, offset) in cameras.items()
    ]}
    if slides:
        data["slides"] = {"path": str(slides)}
    return data


class Studio:
    def __init__(self, root, work):
        self.root, self.work = root, work
        self.project, self.plan = work / "project.json", work / "plan.json"
        self.audio = self.slides = None
        self.cameras = {}
        self.events = Queue(maxsize=256)
        self.busy = self.ready = False
        self.controls = []
        self.source_labels = {}
        root.title("Photo Finish Studio")
        root.geometry("800x620")
        root.minsize(570, 475)
        root.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(root, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Photo Finish Studio", font=("TkDefaultFont", 20, "bold")).pack(anchor="w")
        ttk.Label(frame, text="One presenter · any number of cameras · continuous lavalier").pack(anchor="w", pady=(0, 8))
        sources = ttk.LabelFrame(frame, text="1. Import local recordings", padding=8)
        sources.pack(fill="x")
        self.source(sources, "Lavalier", "audio", "Required: no recording selected")
        self.source(sources, "Slides video", "slides", "Optional: none")
        row = ttk.Frame(sources)
        row.pack(fill="x", pady=4)
        self.button(row, "Add cameras…", self.add_cameras).pack(side="left")
        self.button(row, "Remove selected", self.remove_cameras).pack(side="left", padx=5)
        self.button(row, "Set role / clock offset…", self.camera_options).pack(side="left")
        grid = ttk.Frame(sources)
        grid.pack(fill="x")
        self.grid = ttk.Treeview(grid, columns=("file", "role", "clock"), show="headings", height=5)
        for key, title, width in [("file", "Camera file", 310), ("role", "Role", 90), ("clock", "Start offset", 100)]:
            self.grid.heading(key, text=title)
            self.grid.column(key, width=width, minwidth=75, stretch=key == "file")
        ybar = ttk.Scrollbar(grid, command=self.grid.yview)
        self.grid.configure(yscrollcommand=ybar.set)
        ybar.pack(side="right", fill="y")
        self.grid.pack(side="left", fill="x", expand=True)
        self.grid.bind("<<TreeviewSelect>>", lambda _: self.refresh_buttons())
        review = ttk.LabelFrame(frame, text="2. Analyze and review · 3. Export", padding=8)
        review.pack(fill="both", expand=True, pady=(8, 0))
        row = ttk.Frame(review)
        row.pack(fill="x")
        self.analyze_button = self.button(row, "Analyze", self.analyze)
        self.analyze_button.pack(side="left")
        self.export_button = self.button(row, "Export MP4…", self.export)
        self.export_button.pack(side="left", padx=5)
        self.preview_button = self.button(row, "Preview shot…", self.preview)
        self.preview_button.pack(side="left")
        self.status = tk.StringVar(value="Choose a lavalier and at least one camera.")
        ttk.Label(review, textvariable=self.status).pack(anchor="w", pady=4)
        body = ttk.Frame(review)
        body.pack(fill="both", expand=True)
        self.log = tk.Text(body, wrap="word", height=8, state="disabled")
        bar = ttk.Scrollbar(body, command=self.log.yview)
        self.log.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        files = ttk.Frame(frame)
        files.pack(fill="x", pady=(5, 0))
        self.open_button = self.button(files, "Open project…", self.open)
        self.open_button.pack(side="left")
        self.save_button = self.button(files, "Save project copy…", self.save)
        self.save_button.pack(side="left", padx=5)
        self.refresh_buttons()

    def button(self, parent, name, callback):
        result = ttk.Button(parent, text=name, command=callback)
        self.controls.append(result)
        return result

    def source(self, parent, label, field, empty):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=2)
        display = tk.StringVar(value=empty)
        self.source_labels[field] = display

        def select():
            path = filedialog.askopenfilename(parent=self.root, title=f"Choose {label.lower()}")
            if path:
                source = Path(path).resolve()
                setattr(self, field, source)
                display.set(source.name)
                self.invalidate()

        def clear():
            setattr(self, field, None)
            display.set(empty)
            self.invalidate()

        self.button(row, f"Choose {label.lower()}…", select).pack(side="left")
        if field == "slides":
            self.button(row, "Clear", clear).pack(side="right")
        ttk.Label(row, textvariable=display, width=40).pack(side="left", padx=6)

    def refresh_buttons(self):
        for button in self.controls:
            button.configure(state="disabled" if self.busy else "normal")
        if not self.audio or not self.cameras:
            self.analyze_button.configure(state="disabled")
            self.save_button.configure(state="disabled")
        if not self.ready:
            self.export_button.configure(state="disabled")
            self.preview_button.configure(state="disabled")

    def invalidate(self):
        self.ready = False
        self.status.set("Sources changed. Analyze to prepare a new cut plan.")
        self.refresh_buttons()

    def update_grid(self, *, invalidate=True):
        self.grid.delete(*self.grid.get_children())
        for index, (path, (role, offset)) in enumerate(self.cameras.items()):
            self.grid.insert("", "end", iid=str(index), values=(
                path.name, role, "Automatic" if offset is None else f"{offset:+g} s"))
        if invalidate:
            self.invalidate()

    def add_cameras(self):
        files = filedialog.askopenfilenames(parent=self.root, title="Choose one or more cameras")
        if files:
            for filename in files:
                self.cameras.setdefault(Path(filename).resolve(), ("auto", None))
            self.update_grid()

    def remove_cameras(self):
        paths = list(self.cameras)
        for row in self.grid.selection():
            self.cameras.pop(paths[int(row)])
        self.update_grid()

    def camera_options(self):
        rows = self.grid.selection()
        if len(rows) != 1:
            messagebox.showinfo("Camera options", "Select one camera to edit its options.", parent=self.root)
            return
        path = list(self.cameras)[int(rows[0])]
        role, offset = self.cameras[path]
        role = simpledialog.askstring("Camera role", "Enter auto, main, side, wide, or closeup.",
                                      initialvalue=role, parent=self.root)
        if role is None:
            return
        if role not in {"auto", "main", "side", "wide", "closeup"}:
            messagebox.showerror("Camera role", "Choose one of the listed roles.", parent=self.root)
            return
        entered = simpledialog.askstring("Camera start offset",
            "Leave blank for scratch-audio sync. Positive seconds mean the camera started later.",
            initialvalue="" if offset is None else str(offset), parent=self.root)
        if entered is None:
            return
        try:
            offset = float(entered) if entered.strip() else None
            if offset is not None and not math.isfinite(offset):
                raise ValueError
        except ValueError:
            messagebox.showerror("Camera start offset", "Use a finite number or leave blank.", parent=self.root)
            return
        self.cameras[path] = (role, offset)
        self.update_grid()

    def append(self, line):
        self.log.configure(state="normal")
        self.log.insert("end", line)
        last = int(self.log.index("end-1c").split(".")[0])
        if last > 1000:
            self.log.delete("1.0", f"{last - 999}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def analyze(self):
        if self.busy:
            return
        self.ready = False
        try:
            self.project.write_text(json.dumps(manifest(self.audio, self.cameras, self.slides)), encoding="utf-8")
            self.plan.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))
            self.refresh_buttons()
            return
        self.append("\n--- Analysis ---\n")
        self.run("analysis", ["plan", str(self.project), "-o", str(self.plan)])

    def export(self):
        if self.busy or not self.ready:
            return
        filename = filedialog.asksaveasfilename(parent=self.root, title="Export a new MP4",
                                                defaultextension=".mp4", filetypes=[("MP4", "*.mp4")])
        if filename:
            self.append("\n--- Export (unaltered microphone) ---\n")
            self.run("export", ["render", str(self.project), "--from-plan", str(self.plan),
                                "--no-clean-audio", "-o", str(Path(filename).absolute())])

    def run(self, stage, args):
        self.busy = True
        self.status.set(f"Running {stage} locally…")
        self.refresh_buttons()

        def worker():
            try:
                with subprocess.Popen([sys.executable, "-u", "-m", "photo_finish.cli", *args],
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                      encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL) as proc:
                    for line in proc.stdout:
                        self.events.put(("log", line))
                    code = proc.wait()
                self.events.put(("done", code))
            except OSError as exc:
                self.events.put(("log", f"{exc}\n"))
                self.events.put(("done", 1))

        Thread(target=worker, daemon=True).start()
        self.root.after(50, self.poll, stage)

    def poll(self, stage):
        for _ in range(64):
            try:
                kind, value = self.events.get_nowait()
            except Empty:
                break
            if kind == "log":
                self.append(value)
                continue
            self.busy = False
            if stage == "analysis":
                self.ready = value == 0 and self.plan.is_file()
                if self.ready:
                    self.status.set("Review the cut plan below, then export.")
                    self.review()
                else:
                    self.status.set("Analysis stopped. Review the messages and try again.")
            else:
                self.status.set("Export finished." if value == 0 else "Export stopped. Review the messages and retry.")
            self.refresh_buttons()
            return
        self.root.after(50, self.poll, stage)

    def review(self):
        try:
            plan = json.loads(self.plan.read_text(encoding="utf-8"))
            self.append(f"\nContinuous microphone: {plan['duration']:.2f} seconds\n"
                        f"{len(plan['shots'])} planned visual shots\n")
            labels = {f"camera-{i}": path.name for i, path in enumerate(self.cameras, 1)}
            if self.slides:
                labels["slides"] = self.slides.name
            for shot in plan["shots"][:50]:
                self.append(f"{shot['start']:8.2f}–{shot['end']:8.2f}s  "
                            f"{labels.get(shot['source'], shot['source'])}  "
                            f"{shot.get('reason') or ''}\n")
            if len(plan["shots"]) > 50:
                self.append("Showing the first 50 shots. Use the CLI for a full editable JSON plan.\n")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.ready = False
            self.status.set("Cut plan could not be read. Analyze again.")
            self.append(f"{exc}\n")

    def preview(self):
        if self.busy or not self.ready:
            return
        try:
            plan = EditPlan.load(self.plan)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            messagebox.showerror("Cannot preview the cut", str(exc), parent=self.root)
            return
        number = simpledialog.askinteger(
            "Preview a planned shot", f"Shot number (1–{len(plan.shots)})",
            initialvalue=1, minvalue=1, maxvalue=len(plan.shots), parent=self.root)
        if number is None:
            return
        self.busy = True
        self.refresh_buttons()
        self.status.set(f"Decoding shot {number} locally…")

        def worker():
            try:
                still = preview_cut(load_project(self.project), plan, number - 1)
            except (OSError, ValueError, RuntimeError, KeyError) as exc:
                self.events.put(("preview-error", str(exc)))
            else:
                self.events.put(("preview", still))

        Thread(target=worker, daemon=True).start()
        self.root.after(50, self.poll_preview, number)

    def poll_preview(self, number):
        try:
            kind, value = self.events.get_nowait()
        except Empty:
            self.root.after(50, self.poll_preview, number)
            return
        self.busy = False
        self.refresh_buttons()
        if kind == "preview-error":
            self.status.set("Picture unavailable. The plan remains unchanged.")
            messagebox.showerror("Cannot preview the cut", value, parent=self.root)
            return
        self.show_preview(number, value)
        self.status.set(f"Decoded shot {number}. Review more shots or export.")

    def show_preview(self, number, still):
        window = tk.Toplevel(self.root)
        window.title(f"Shot {number} source preview")
        body = ttk.Frame(window, padding=10)
        body.pack(fill="both", expand=True)
        picture = tk.PhotoImage(master=window, data=b64encode(still.image), format="png")
        image = ttk.Label(body, image=picture)
        image.picture = picture  # Keep the Tk image alive for the lifetime of this label.
        image.pack()
        detail = (f"Primary source: {still.source}\n"
                  f"Timeline {still.timeline_seconds:.3f}s  ·  Source {still.source_seconds:.3f}s\n"
                  "Silent source still. Crops, grades and final overlays are not shown.")
        if still.presenter:
            detail += f"\nThe planned presenter overlay uses {still.presenter}."
        ttk.Label(body, text=detail, wraplength=480).pack(anchor="w", pady=(8, 6))
        close = ttk.Button(body, text="Close preview", command=window.destroy)
        close.pack(anchor="e")
        close.focus_set()
        window.bind("<Escape>", lambda _: window.destroy())

    def save(self):
        if self.busy:
            return
        filename = filedialog.asksaveasfilename(
            parent=self.root, title="Save a new Photo Finish project copy",
            defaultextension=".photo-finish.json", filetypes=[("Photo Finish project", "*.photo-finish.json")])
        if not filename:
            return
        try:
            plan = json.loads(self.plan.read_text(encoding="utf-8")) if self.ready else None
            save_document(Path(filename), manifest(self.audio, self.cameras, self.slides), plan)
        except (OSError, ValueError, KeyError, RecursionError) as exc:
            messagebox.showerror("Project could not be saved", str(exc), parent=self.root)
        else:
            self.status.set("Saved a project copy; the source media were not copied.")

    def open(self):
        if self.busy:
            return
        filename = filedialog.askopenfilename(
            parent=self.root, title="Open a Photo Finish project",
            filetypes=[("Photo Finish project", "*.photo-finish.json"), ("JSON files", "*.json")])
        if not filename:
            return
        try:
            audio, cameras, slides, plan = load_document(Path(filename))
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RuntimeError) as exc:
            messagebox.showerror("Project could not be opened", str(exc), parent=self.root)
            return
        if self.audio or self.cameras or self.slides:
            if not messagebox.askyesno("Replace current session?",
                                       "Open the saved copy and replace the current session?",
                                       parent=self.root):
                return
        self.audio, self.cameras, self.slides = audio, cameras, slides
        self.source_labels["audio"].set(audio.name)
        self.source_labels["slides"].set(slides.name if slides else "Optional: none")
        self.update_grid(invalidate=False)
        self.ready = False
        self.append(f"\n--- Opened {Path(filename).name} ---\n")
        try:
            self.project.write_text(json.dumps(manifest(audio, cameras, slides)), encoding="utf-8")
            if plan is not None:
                self.plan.write_text(json.dumps(plan), encoding="utf-8")
                self.ready = True
                self.status.set("Saved plan opened. Review it below, then export.")
                self.review()
            else:
                self.status.set("Project opened. Analyze to prepare a cut plan.")
        except (OSError, ValueError) as exc:
            self.status.set("Project opened, but the plan could not be staged. Analyze again.")
            self.append(f"{exc}\n")
        self.refresh_buttons()

    def close(self):
        if self.busy:
            messagebox.showinfo("Photo Finish is still working", "Wait for the current action to finish.",
                                parent=self.root)
        else:
            self.root.destroy()


def main():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Photo Finish Studio needs a graphical desktop: {exc}", file=sys.stderr)
        return 1
    with TemporaryDirectory(prefix="photo-finish-studio-") as work:
        Studio(root, Path(work))
        root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
