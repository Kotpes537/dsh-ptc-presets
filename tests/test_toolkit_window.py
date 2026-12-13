"""Exercise the real Tk controls on a machine with a graphical display."""
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
import tkinter as tk
from tkinter import ttk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "toolkit"))
import app


class WindowTest(TestCase):
    def test_install_from_window(self):
        try:
            window = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(window.destroy)
        with TemporaryDirectory() as temp:
            home = Path(temp)
            profile = home/"profiles/desktop"
            profile.mkdir(parents=True)
            executable = home/("dsh.cmd" if os.name == "nt" else "dsh")
            executable.write_text("@echo off\necho 0.2.2-rc.5\n" if os.name == "nt" else "#!/bin/sh\necho 0.2.2-rc.5\n")
            executable.chmod(0o700)
            def all_controls(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from all_controls(child)
            def use_window():
                window.update_idletasks()
                controls = list(all_controls(window))
                buttons = [w for w in controls if isinstance(w, ttk.Button)]
                next(w for w in reversed(buttons) if w["text"]=="Обзор…").invoke()
                next(w for w in controls if isinstance(w, ttk.Checkbutton) and w["text"]=="Ревью").invoke()
                next(w for w in buttons if w["text"]=="Установить выбранное").invoke()
            payload = Path(os.environ.get("TOOLKIT_PAYLOAD", ROOT/"toolkit/payload.zip"))
            with mock.patch.dict(os.environ, {"DSH_HOME":str(home)}), mock.patch.object(sys, "_MEIPASS", str(payload.parent),create=True), mock.patch.object(tk,"Tk",return_value=window), mock.patch.object(window,"mainloop",side_effect=use_window), mock.patch.object(app.filedialog,"askopenfilename",return_value=str(executable)), mock.patch.object(app.messagebox,"showinfo") as info, mock.patch.object(app.messagebox,"showerror") as error:
                app.main()
            error.assert_not_called()
            info.assert_called_once()
            self.assertIn("preset-review",(profile/"cordis.patch.yml").read_text(encoding="utf8"))
