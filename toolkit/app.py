import os
from pathlib import Path
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from catalog import Catalog
from diagnostics import check_profile, default_cli, probe, verify_patch
from transaction import install, rollback


def main():
    root = tk.Tk()
    root.title("DSH Toolkit имени Неткача")
    root.geometry("840x740")
    archive = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "payload.zip"
    try:
        catalog = Catalog(archive)
    except Exception as exc:
        messagebox.showerror("Ошибка комплекта", str(exc), parent=root)
        root.destroy()
        return
    panel = ttk.Frame(root, padding=12)
    panel.pack(fill="both", expand=True)
    panel.columnconfigure(1, weight=1)
    panel.rowconfigure(4, weight=1)
    profile = tk.StringVar(value=str(Path(os.environ.get("DSH_HOME", Path.home()/".dsh"))/"profiles"/"desktop"))
    cli = tk.StringVar(value=default_cli())
    query = tk.StringVar()
    selection = set()
    def choose(var, picker):
        value = picker(parent=root)
        if value:
            var.set(value)
    for row, (label, var, picker) in enumerate([("Папка профиля", profile, filedialog.askdirectory),
                                                ("Файл DSH CLI", cli, filedialog.askopenfilename)]):
        ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w")
        ttk.Entry(panel, textvariable=var).grid(row=row, column=1, sticky="ew", padx=5)
        ttk.Button(panel, text="Обзор…", command=lambda v=var,p=picker: choose(v,p)).grid(row=row, column=2)
    ttk.Label(panel, text="Поиск").grid(row=2, column=0, sticky="w")
    ttk.Entry(panel, textvariable=query).grid(row=2,column=1,columnspan=2,sticky="ew")
    ttk.Label(panel,text="Выберите пресеты, команды и дополнения").grid(row=3,column=0,columnspan=3,sticky="w",pady=6)
    frame = ttk.Frame(panel)
    frame.grid(row=4,column=0,columnspan=3,sticky="nsew")
    canvas = tk.Canvas(frame, highlightthickness=0)
    bar = ttk.Scrollbar(frame,orient="vertical",command=canvas.yview)
    canvas.configure(yscrollcommand=bar.set)
    bar.pack(side="right",fill="y")
    canvas.pack(fill="both",expand=True)
    entries = ttk.Frame(canvas)
    canvas.create_window(0,0,window=entries,anchor="nw")
    entries.bind("<Configure>",lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
    summary = tk.Text(panel, height=4, wrap="word", state="disabled")
    summary.grid(row=6, column=0, columnspan=3, sticky="ew")
    def refresh():
        resolved = catalog.resolve(selection)
        names = lambda keys: ", ".join(catalog.choices[k] for k in catalog.choices if k in keys) or "—"
        summary.configure(state="normal")
        summary.delete("1.0", "end")
        summary.insert("1.0", "Выбрано: " + names(selection) + "\nЗависимости: " + names(resolved-selection)
                    + f"\nИтого компонентов: {len(resolved) + int(memory.get())}" + (" (включая Mnemon)" if memory.get() else "") + (" и общие модули High/Max" if resolved else ""))
        summary.configure(state="disabled")
    def toggle(key, var):
        if var.get():
            selection.add(key)
        else:
            selection.discard(key)
        refresh()
    def redraw(*_):
        for child in entries.winfo_children():
            child.destroy()
        for key, name in catalog.choices.items():
            if query.get().casefold() not in (name+" "+key).casefold():
                continue
            var = tk.BooleanVar(value=key in selection)
            ttk.Checkbutton(entries,text=name,variable=var,command=lambda k=key,v=var:toggle(k,v)).pack(anchor="w")
    query.trace_add("write", redraw)
    redraw()
    memory = tk.BooleanVar(value=False)
    def confirm_memory():
        if memory.get():
            try:
                from mnemon import configure
                folder = Path(profile.get())
                configure(folder, (folder / "cordis.patch.yml").read_bytes())
            except Exception as exc:
                memory.set(False)
                messagebox.showerror("Настройка Mnemon недоступна", str(exc), parent=root)
                refresh()
                return
        if memory.get() and not messagebox.askyesno("Фоновые расходы Mnemon",
                "Проверки памяти могут вызывать платную модель в фоне. Настроить служебную deepseek-flash, таймер 2 минуты и до 4 проверок с интервалом 15 минут?", parent=root):
            memory.set(False)
        refresh()
    ttk.Checkbutton(panel,text="Настроить установленный Mnemon 0.5.52",variable=memory,command=confirm_memory).grid(row=5,columnspan=3,sticky="w")
    profile.trace_add("write", lambda *_: (memory.set(False), refresh()))
    refresh()
    buttons=ttk.Frame(panel)
    buttons.grid(row=7,columnspan=3,pady=8)
    def run(action):
        try:
            location = Path(profile.get())
            if not location.is_absolute() or not location.is_dir():
                raise ValueError("Выберите существующую папку профиля.")
            if action != "rollback":
                check_profile(location)
            if action == "install":
                msg = install(location, catalog, selection, lambda: probe(cli.get()), mnemon=memory.get(), verify=lambda data: verify_patch(cli.get(), data))
            elif action == "rollback":
                if not messagebox.askyesno("Откат",f"Восстановить предыдущую установку в {location}?"):
                    return
                msg = rollback(location)
            else:
                msg = probe(cli.get()) + f"\nПрофиль: {location}\nРезервные копии: {location / '.netkach-backups'}"
            messagebox.showinfo("DSH Toolkit",msg,parent=root)
        except Exception as exc:
            messagebox.showerror("Операция остановлена",str(exc),parent=root)
    for title,action in [("Диагностика","probe"),("Установить выбранное","install"),("Откатить","rollback")]:
        ttk.Button(buttons,text=title,command=lambda a=action:run(a)).pack(side="left",padx=4)
    root.mainloop()


if __name__ == "__main__":
    main()
