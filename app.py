#!/usr/bin/env python3
"""Zotify Desktop: a standalone Tk GUI managing a private Zotify installation.
No Python packages are needed to launch the GUI itself.
"""
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
# Frozen children dispatch the bundled CLI before creating any GUI.
if getattr(sys, 'frozen', False) and len(sys.argv) > 1 and sys.argv[1] == '--zotify-cli':
    sys.argv = [sys.argv[0], *sys.argv[2:]]
    from zotify.__main__ import main
    main()
    sys.exit(0)

import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from download_state import redact
import runtime

from runtime import (APP_HOME, VENV, SETTINGS_FILE, INSTALL_URL, REPOSITORY,
                     find_binary, find_ffmpeg, find_ffprobe, working_ffmpeg, command_env,
                     chosen_python, save_preferences, queue_args)
BG = '#111419'; PANEL = '#1b2028'; PANEL2 = '#252c35'; FG = '#f0f4f8'; MUTED = '#aab6c5'; GREEN = '#37c989'; BORDER = '#303a46'
FONT = ('Helvetica Neue', 12) if sys.platform == 'darwin' else ('Arial', 11)


def zotify_bin():
    name = 'zotify.exe' if os.name == 'nt' else 'zotify'
    return VENV / ('Scripts' if os.name == 'nt' else 'bin') / name


def venv_python():
    return VENV / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def zotify_command():
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--zotify-cli']
    if os.environ.get('ZOTIFY_BUNDLED') == '1':
        return [runtime.bundled_python(), '-m', 'zotify']
    if zotify_bin().is_file():
        return [str(zotify_bin())]
    return None


class Application:
    def __init__(self, root):
        self.root = root
        self.root.title('Zotify Desktop')
        self.root.geometry('960x695')
        self.root.minsize(780, 550)
        self.root.configure(bg=BG)
        self.events = queue.Queue()
        self.proc = None
        self.busy = False
        self.jobs = []
        self.stop_flag = False
        self.soul_manager = None
        self.soul_busy = False
        APP_HOME.mkdir(parents=True, exist_ok=True)
        self.settings = {'output': str(Path.home() / 'Music' / 'Zotify'), 'quality': 'auto', 'format': 'ogg'}
        try: self.settings.update(json.loads(SETTINGS_FILE.read_text()))
        except Exception: pass
        self.output_var = tk.StringVar(value=self.settings['output'])
        self.quality_var = tk.StringVar(value=self.settings['quality'])
        self.format_var = tk.StringVar(value=self.settings['format'])
        self.url_var = tk.StringVar()
        self.status_var = tk.StringVar(value='Checking installation...')
        self.build()
        self.root.after(120, self.pump)
        self.refresh_status()
        self.root.protocol('WM_DELETE_WINDOW', self.close)

    def label(self, parent, text, size=12, color=FG, bold=False, **kwargs):
        return tk.Label(parent, text=text, bg=parent.cget('bg'), fg=color,
                        font=(FONT[0], size, 'bold' if bold else 'normal'), **kwargs)

    def btn(self, parent, text, command, accent=False, width=None):
        # Aqua ignores tk.Button background colors, making light labels invisible.
        style = ttk.Style()
        name = 'Accent.TButton' if accent else 'Secondary.TButton'
        style.configure(name, background=GREEN if accent else PANEL2,
                        foreground='#06150f' if accent else FG,
                        padding=(15, 9), font=(FONT[0], 11, 'bold'))
        style.map(name, background=[('active', '#5ce2a6' if accent else BORDER)],
                  foreground=[('disabled', MUTED)])
        b = ttk.Button(parent, text=text, command=command, style=name, cursor='hand2')
        if width: b.configure(width=width)
        return b

    def entry(self, parent, variable):
        return tk.Entry(parent, textvariable=variable, bg=PANEL2, fg=FG, insertbackground=FG,
                        highlightbackground=BORDER, highlightcolor=GREEN, highlightthickness=1,
                        relief='flat', font=FONT, bd=7)

    def pane(self, parent, pady=12):
        f = tk.Frame(parent, bg=PANEL, padx=20, pady=pady, highlightbackground=BORDER, highlightthickness=1)
        f.pack(fill='x', pady=(0, 12))
        return f

    def build(self):
        top = tk.Frame(self.root, bg=BG, padx=24, pady=18); top.pack(fill='x')
        self.label(top, '◉  ZOTIFY DESKTOP', 19, GREEN, True).pack(side='left')
        self.label(top, '  ·  setup, manage, and use Zotify in one place', 11, MUTED).pack(side='left')
        self.btn(top, 'GitHub ↗', lambda: webbrowser.open(REPOSITORY)).pack(side='right')

        style = ttk.Style()
        style.theme_use('clam')
        style.configure('TNotebook', background=BG, borderwidth=0)
        style.configure('TNotebook.Tab', background=PANEL, foreground=MUTED, padding=(22, 11), font=FONT)
        style.map('TNotebook.Tab', background=[('selected', PANEL2)], foreground=[('selected', GREEN)])
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill='both', expand=True, padx=24, pady=(0, 16))
        self.setup_tab = self.make_tab('①  Setup')
        self.home_tab = self.make_tab('②  Home & Queue')
        self.settings_tab = self.make_tab('③  Settings')
        self.log_tab = self.make_tab('④  Logs')
        self.soul_tab = self.make_tab('⑤  Soulseek')
        self.build_setup(); self.build_home(); self.build_settings(); self.build_logs()
        self.build_soulseek()
        bottom = tk.Frame(self.root, bg=BG, padx=24, pady=9); bottom.pack(fill='x')
        tk.Label(bottom, textvariable=self.status_var, bg=BG, fg=MUTED, font=(FONT[0], 10)).pack(side='left')
        self.btn(bottom, 'Refresh status', self.refresh_status).pack(side='right')

    def make_tab(self, title):
        outer = tk.Frame(self.tabs, bg=BG, padx=13, pady=18)
        self.tabs.add(outer, text=title)
        if 'Setup' in title:
            canvas = tk.Canvas(outer, bg=BG, highlightthickness=0)
            scrollbar = ttk.Scrollbar(outer, orient='vertical', command=canvas.yview)
            canvas.configure(yscrollcommand=scrollbar.set)
            scrollbar.pack(side='right', fill='y')
            canvas.pack(side='left', fill='both', expand=True)
            content = tk.Frame(canvas, bg=BG)
            window = canvas.create_window((0, 0), window=content, anchor='nw')
            content.bind('<Configure>', lambda event: canvas.configure(scrollregion=canvas.bbox('all')))
            canvas.bind('<Configure>', lambda event: canvas.itemconfigure(window, width=event.width))
            outer.content = content
        return outer

    def build_setup(self):
        parent = getattr(self.setup_tab, 'content', self.setup_tab)
        self.label(parent, 'Installation & first-run setup', 20, FG, True).pack(anchor='w', pady=(0, 5))
        self.label(parent, 'Manage the bundled music tools and verify their installation.', 11, MUTED).pack(anchor='w', pady=(0, 18))
        p = self.pane(parent)
        self.python_status = self.label(p, '', 12); self.python_status.pack(anchor='w', pady=4)
        self.git_status = self.label(p, '', 12); self.git_status.pack(anchor='w', pady=4)
        self.ffmpeg_status = self.label(p, '', 12); self.ffmpeg_status.pack(anchor='w', pady=4)
        self.zotify_status = self.label(p, '', 12); self.zotify_status.pack(anchor='w', pady=4)
        buttons = tk.Frame(p, bg=PANEL); buttons.pack(anchor='w', pady=(14, 2))
        self.install_button = self.btn(buttons, 'Install / Repair Zotify', self.install, True)
        self.install_button.pack(side='left', padx=(0, 8))
        if os.environ.get('ZOTIFY_BUNDLED') == '1':
            self.install_button.configure(text='Verify Bundled Components', command=self.verify_bundled)
        else:
            self.btn(buttons, 'Install FFmpeg with Homebrew', self.install_ffmpeg).pack(side='left', padx=(0, 8))
            self.btn(buttons, 'Install Python & Git', self.install_dependencies).pack(side='left')
        self.btn(p, 'Choose FFmpeg executable…', self.choose_ffmpeg).pack(anchor='w', pady=(8, 0))
        p2 = self.pane(parent)
        self.label(p2, 'Authentication', 14, FG, True).pack(anchor='w', pady=(0, 6))
        self.label(p2, 'Zotify handles its own Spotify sign-in. Sign in through Spotify in your browser.\nNever enter passwords into this GUI; follow Zotify’s official sign-in flow.', 11, MUTED, justify='left').pack(anchor='w')
        self.btn(p2, 'Sign in with Spotify', self.run_interactive).pack(anchor='w', pady=(12, 0))
        footer = 'Includes Python, Zotify, FFmpeg, FFprobe and Soulseek. No Terminal setup is needed.' if os.environ.get('ZOTIFY_BUNDLED') == '1' else 'Install Python 3.11, Git, FFmpeg and Zotify before using the source GUI.'
        self.label(parent, footer, 10, MUTED, justify='left').pack(anchor='w', pady=4)


    def verify_bundled(self):
        if self.busy:
            return
        self.stop_flag = False
        self.busy = True
        def verify():
            self.push('busy', True)
            try:
                from backend import Bridge
                self.backend_bridge = Bridge(self.bridge_event, queue_path=APP_HOME / 'tk-queue.json')
                self.backend_bridge.operation({'id': 'component-check', 'action': 'check'})
            finally:
                self.backend_bridge = None
                self.push('busy', False)
                self.push('refresh')
        threading.Thread(target=verify, daemon=True).start()

    def build_soulseek(self):
        from soulseek_tk import SoulseekPanel
        self.soul_panel = SoulseekPanel(self, self.soul_tab)
        self.soul_status = self.soul_panel.status
        self.soul_buttons = self.soul_panel.buttons

    def render_soulseek(self, state):
        self.soul_panel.render(state)

    def build_home(self):
        self.label(self.home_tab, 'Add to queue', 20, FG, True).pack(anchor='w', pady=(0, 12))
        p = self.pane(self.home_tab)
        self.label(p, 'Spotify song, album or playlist URL', 11, MUTED).pack(anchor='w')
        inp = tk.Frame(p, bg=PANEL); inp.pack(fill='x', pady=(8, 0))
        self.entry(inp, self.url_var).pack(side='left', fill='x', expand=True, padx=(0, 8))
        self.btn(inp, 'Add URL', self.add_url, True).pack(side='right')
        self.url_var.trace_add('write', lambda *_: None)
        self.label(self.home_tab, 'Queue', 15, FG, True).pack(anchor='w', pady=(6, 8))
        qp = self.pane(self.home_tab, 8)
        self.queue_box = tk.Listbox(qp, bg=PANEL, fg=FG, selectbackground=PANEL2,
                                    selectforeground=GREEN, relief='flat', highlightthickness=0,
                                    height=7, font=(FONT[0], 11))
        self.queue_box.pack(fill='both', expand=True)
        row = tk.Frame(qp, bg=PANEL); row.pack(fill='x', pady=(8, 0))
        self.btn(row, 'Start queue', self.start_queue, True).pack(side='left', padx=(0, 8))
        self.btn(row, 'Stop', self.stop).pack(side='left', padx=(0, 8))
        self.btn(row, 'Remove selected', self.remove_selected).pack(side='left', padx=(0, 8))
        self.btn(row, 'Open music folder', self.open_music).pack(side='right')
        self.label(self.home_tab, 'Use the Logs tab to see live output. Only download material you have permission to save.', 10, MUTED).pack(anchor='w')

    def build_settings(self):
        self.label(self.settings_tab, 'Preferences', 20, FG, True).pack(anchor='w', pady=(0, 12))
        p = self.pane(self.settings_tab)
        self.label(p, 'Output folder', 11, MUTED).pack(anchor='w')
        row = tk.Frame(p, bg=PANEL); row.pack(fill='x', pady=(7, 17))
        self.entry(row, self.output_var).pack(side='left', fill='x', expand=True, padx=(0, 8))
        self.btn(row, 'Browse...', self.browse_output).pack(side='right')
        self.label(p, 'Audio format', 11, MUTED).pack(anchor='w')
        ttk.Combobox(p, textvariable=self.format_var, values=list(dict.fromkeys(['copy', 'ogg', 'mp3', 'opus', 'aac', 'vorbis', self.settings['format']])), state='readonly', width=21).pack(anchor='w', pady=(6, 18))
        self.label(p, 'Download quality', 11, MUTED).pack(anchor='w')
        ttk.Combobox(p, textvariable=self.quality_var, values=['auto', 'normal', 'high', 'very-high'], state='readonly', width=21).pack(anchor='w', pady=(6, 18))
        self.btn(p, 'Save preferences', self.save_settings, True).pack(anchor='w')
        self.label(self.settings_tab, 'Available quality depends on account permissions. Non-OGG formats may require FFmpeg.', 10, MUTED).pack(anchor='w')

    def build_logs(self):
        heading = tk.Frame(self.log_tab, bg=BG); heading.pack(fill='x', pady=(0, 10))
        self.label(heading, 'Console output', 20, FG, True).pack(side='left')
        self.btn(heading, 'Clear log', lambda: self.log_text.delete('1.0', 'end')).pack(side='right')
        self.log_text = tk.Text(self.log_tab, bg=PANEL, fg=FG, insertbackground=FG, wrap='word',
                                relief='flat', padx=14, pady=14, highlightthickness=1,
                                highlightbackground=BORDER, font=('Menlo', 10) if sys.platform == 'darwin' else ('Courier', 10))
        self.log_text.pack(fill='both', expand=True)
        self.log('Zotify Desktop ready. Open Setup to verify your music tools.\n')

    def log(self, message):
        self.log_text.insert('end', redact(message))
        self.log_text.see('end')

    def push(self, kind, value=None): self.events.put((kind, value))

    def pump(self):
        try:
            for _ in range(150):
                kind, value = self.events.get_nowait()
                if kind == 'log': self.log(value)
                elif kind == 'authorization': webbrowser.open(value)
                elif kind == 'busy':
                    self.busy = value
                    self.install_button.configure(state='disabled' if value else 'normal')
                elif kind == 'status': self.status_var.set(value)
                elif kind == 'refresh': self.refresh_status()
                elif kind == 'jobdone':
                    idx, success = value
                    if 0 <= idx < len(self.jobs):
                        self.jobs[idx]['status'] = success.capitalize() if isinstance(success, str) else ('Complete' if success else 'Failed')
                        self.render_jobs()
                elif kind == 'tablogs': self.tabs.select(self.log_tab)
                elif kind == 'soulstate': self.render_soulseek(value)
                elif kind == 'soul_busy':
                    self.soul_busy = value
                    for button in self.soul_buttons:
                        button.configure(state='disabled' if value else 'normal')
                elif kind == 'soul_error': self.soul_status.set(value)
        except queue.Empty: pass
        self.root.after(100, self.pump)

    def refresh_status(self):
        py = 'Bundled' if (getattr(sys, 'frozen', False) or os.environ.get('ZOTIFY_BUNDLED') == '1') else chosen_python(); git = find_binary('git'); ffmpeg = find_ffmpeg(self.settings); ffprobe = find_ffprobe(self.settings); z = zotify_command() is not None
        self.python_status.configure(text=('✓' if py else '✕') + f'  Python compatible: {py or "Not found (3.10+ required)"}', fg=GREEN if py else '#ffae87')
        self.git_status.configure(text=('✓' if git else '✕') + f'  Git: {git or "Not found"}', fg=GREEN if git else '#ffae87')
        self.ffmpeg_status.configure(text=('✓' if ffmpeg else '✕') + f'  FFmpeg: {ffmpeg or "Not found"} · FFprobe: {"Ready" if ffprobe else "Missing"}', fg=GREEN if ffmpeg and ffprobe else '#ffae87')
        self.zotify_status.configure(text=('✓' if z else '✕') + f'  Zotify runtime: {"Ready" if z else "Not installed"}', fg=GREEN if z else '#ffae87')
        self.status_var.set('Zotify and FFmpeg ready' if z and ffmpeg and ffprobe else 'FFmpeg / FFprobe missing · go to Setup' if z else 'Zotify not installed · go to Setup')

    def install(self):
        if self.busy: return
        py = chosen_python()
        if getattr(sys, 'frozen', False) or os.environ.get('ZOTIFY_BUNDLED') == '1':
            messagebox.showinfo('Bundled Zotify', 'This application includes Zotify. To upgrade it, rebuild the app with the current fork.'); return
        if not py or not find_binary('git'):
            messagebox.showerror('Missing requirements', 'Install Python 3.11 and Git first. On macOS with Homebrew:\n\nbrew install python@3.11 git\n\nThen click Refresh status.')
            return
        if not messagebox.askyesno('Install Zotify', 'Download and install Zotify from the Googolplexed0 fork into a private Python environment?\n\nSource: https://github.com/Googolplexed0/zotify\nDestination: ' + str(VENV)):
            return
        self.busy = True
        self.stop_flag = False
        self.push('tablogs')
        def task():
            self.push('busy', True)
            try:
                if not venv_python().exists():
                    if self.command([py, '-m', 'venv', str(VENV)]) != 0: return
                if self.command([str(venv_python()), '-m', 'pip', 'install', '--upgrade', 'pip']) != 0: return
                if self.command([str(venv_python()), '-m', 'pip', 'install', '--upgrade', INSTALL_URL]) != 0: return
                if self.command([str(venv_python()), '-m', 'pip', 'check']) != 0: return
                if self.command([str(zotify_bin()), '--help']) != 0: return
                self.push('log', '\n✓ Zotify installation and dependency checks finished.\n')
            finally:
                self.push('busy', False); self.push('refresh', None)
        threading.Thread(target=task, daemon=True).start()

    def choose_ffmpeg(self):
        path = filedialog.askopenfilename(title='Choose the FFmpeg executable')
        if not path: return
        if Path(path).stem != 'ffmpeg' or not working_ffmpeg(path):
            messagebox.showerror('Invalid FFmpeg', 'Choose an executable named ffmpeg that passes “ffmpeg -version”.'); return
        updated = dict(self.settings, ffmpeg_path=path)
        try: save_preferences(updated)
        except Exception as exc:
            messagebox.showerror('Cannot save preferences', str(exc)); return
        self.settings = updated
        self.refresh_status()

    def install_dependencies(self):
        self.install_brew_packages(['python@3.11', 'git'])

    def install_ffmpeg(self):
        self.install_brew_packages(['ffmpeg'])

    def install_brew_packages(self, packages):
        if self.busy: return
        brew = find_binary('brew')
        if not brew:
            messagebox.showinfo('Homebrew required', 'Install Homebrew from https://brew.sh, then retry. You can also choose an existing FFmpeg executable in Setup.')
            webbrowser.open('https://brew.sh')
            return
        if not messagebox.askyesno('Install dependencies', 'Run “brew install ' + ' '.join(packages) + '”?'):
            return
        self.busy = True
        self.stop_flag = False
        self.push('tablogs')
        def work():
            self.push('busy', True)
            try:
                if self.command([brew, 'install', *packages]) != 0:
                    self.push('log', 'Installation failed. Review the Homebrew output above before retrying.\n')
                elif 'ffmpeg' in packages and not find_ffmpeg(self.settings):
                    self.push('log', 'Homebrew finished, but FFmpeg did not pass its executable check.\n')
                else:
                    self.push('log', 'Dependency installation finished.\n')
            finally:
                self.push('busy', False); self.push('refresh')
        threading.Thread(target=work, daemon=True).start()

    def command(self, args, cwd=None, interactive=False):
        self.push('log', '\n$ ' + ' '.join(str(s) for s in args) + '\n')
        try:
            env = command_env(self.settings)
            # stdin is detached: interactive login may need external authentication; clearly surface errors.
            proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, bufsize=1, errors='replace', start_new_session=True, **runtime.subprocess_options())
            self.proc = proc
            for line in iter(proc.stdout.readline, ''):
                self.push('log', line)
                for url in re.findall(r'https://accounts\.spotify\.com/[^\s\x1b]+', line):
                    self.push('authorization', url)
                if self.stop_flag:
                    try: os.killpg(proc.pid, signal.SIGTERM) if os.name != 'nt' else proc.terminate()
                    except Exception: pass
                    break
            ret = proc.wait()
            self.push('log', f'\nProcess exited with code {ret}\n')
            return ret
        except Exception as exc:
            self.push('log', f'ERROR: {exc}\n')
            return 1
        finally: self.proc = None

    def bridge_event(self, event):
        if event['event'] == 'log': self.push('log', event.get('text', ''))
        elif event['event'] == 'authorization': self.push('authorization', event['url'])
        elif event['event'] == 'authentication':
            auth = event['authentication']
            self.push('status', 'Connected: ' + (auth.get('username') or 'Spotify') if auth.get('verified') else 'Spotify: ' + auth['state'])
        elif event['event'] == 'job' and event['job']['state'] in ('completed', 'failed', 'skipped', 'cancelled'):
            job = event['job']
            self.push('log', f"\n{job['state'].upper()}: {job.get('verified_count', 0)} verified outputs. {job.get('error') or ''}\n")
            for file in job.get('files', []): self.push('log', 'Saved file: ' + file['path'] + '\n')

    def run_interactive(self):
        if self.busy: return
        if not zotify_command():
            messagebox.showinfo('Install first', 'Install Zotify on the Setup tab first.'); return
        self.busy = True
        self.stop_flag = False
        self.tabs.select(self.log_tab)
        def work():
            from backend import Bridge
            self.push('busy', True)
            try:
                self.backend_bridge = Bridge(self.bridge_event, queue_path=APP_HOME / 'tk-queue.json')
                self.backend_bridge.operation({'id': 'tk-login', 'action': 'login'})
            finally:
                self.backend_bridge = None
                self.push('busy', False)
        threading.Thread(target=work, daemon=True).start()

    def add_url(self):
        url = self.url_var.get().strip()
        if not re.fullmatch(r'https://open\.spotify\.com/(track|album|artist|playlist|episode|show)/[A-Za-z0-9]+(?:\?[^\s]*)?', url):
            messagebox.showwarning('Invalid URL', 'Paste a valid open.spotify.com link for a track, album, artist, playlist, episode, or show.')
            return
        self.jobs.append({'url': url, 'status': 'Queued'})
        self.url_var.set(''); self.render_jobs()

    def render_jobs(self):
        self.queue_box.delete(0, 'end')
        for job in self.jobs: self.queue_box.insert('end', f"{job['status']:10}  {job['url']}")

    def remove_selected(self):
        for i in reversed(self.queue_box.curselection()):
            if self.jobs[i]['status'] == 'Queued': del self.jobs[i]
        self.render_jobs()

    def save_settings(self):
        if self.format_var.get() not in ('copy', 'ogg', 'mp3', 'opus', 'aac', 'vorbis', 'flac', 'wav') or self.quality_var.get() not in ('auto', 'normal', 'high', 'very-high', 'very_high'):
            messagebox.showerror('Invalid settings', 'Select a supported format and quality.'); return
        self.settings.update({'output': self.output_var.get().strip(), 'quality': self.quality_var.get(), 'format': self.format_var.get()})
        try:
            save_preferences(self.settings)
            messagebox.showinfo('Saved', 'Preferences saved.')
        except Exception as exc: messagebox.showerror('Error', str(exc))

    def browse_output(self):
        p = filedialog.askdirectory(initialdir=str(Path.home()))
        if p: self.output_var.set(p)

    def open_music(self):
        path = Path(self.output_var.get()).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        if sys.platform == 'darwin': subprocess.Popen(['open', str(path)])
        elif os.name == 'nt': os.startfile(str(path))
        else: subprocess.Popen(['xdg-open', str(path)])

    def start_queue(self):
        if self.busy: messagebox.showinfo('Busy', 'Another operation is running.'); return
        if not zotify_command(): messagebox.showwarning('Not installed', 'Install Zotify from Setup first.'); self.tabs.select(self.setup_tab); return
        if self.format_var.get() not in ('copy', 'ogg', 'mp3', 'opus', 'aac', 'vorbis'):
            messagebox.showwarning('Unsupported format', 'This fork does not support FLAC/WAV output. Choose a supported format; your saved selection was preserved.'); return
        if not find_ffmpeg(self.settings) or not find_ffprobe(self.settings):
            messagebox.showwarning('FFmpeg required', 'Install FFmpeg and FFprobe or choose a working FFmpeg executable with FFprobe beside it in Setup.'); return
        try: self.save_without_popup()
        except Exception as exc:
            messagebox.showerror('Cannot save preferences', str(exc)); return
        if not any(j['status'] == 'Queued' for j in self.jobs): return
        self.busy = True
        self.stop_flag = False; self.tabs.select(self.log_tab)
        def run():
            self.push('busy', True)
            try:
                for idx, job in enumerate(self.jobs):
                    if self.stop_flag: break
                    if job['status'] != 'Queued': continue
                    job['status'] = 'Running'; self.push('status', f'Processing item {idx+1} of {len(self.jobs)}')
                    self.push('log', '\n' + '═' * 48 + '\n')
                    output = str(Path(self.settings['output']).expanduser())
                    Path(output).mkdir(parents=True, exist_ok=True)
                    from backend import Bridge
                    result = []
                    def events(event):
                        self.bridge_event(event)
                        if event['event'] == 'result': result.append(event)
                    self.backend_bridge = Bridge(events, queue_path=APP_HOME / 'tk-queue.json')
                    self.backend_bridge.operation({'id': f'tk-job-{idx}', 'action': 'download', 'url': job['url']})
                    verified = result[-1].get('job', {}) if result else {}
                    self.backend_bridge = None
                    self.push('jobdone', (idx, verified.get('state', 'failed')))
            finally:
                self.push('busy', False); self.push('status', 'Queue completed / stopped')
        threading.Thread(target=run, daemon=True).start()

    def save_without_popup(self):
        self.settings.update({'output': self.output_var.get().strip() or str(Path.home() / 'Music' / 'Zotify'), 'quality': self.quality_var.get(), 'format': self.format_var.get()})
        save_preferences(self.settings)

    def stop(self):
        self.stop_flag = True
        if getattr(self, 'backend_bridge', None): self.backend_bridge.stop()
        if self.proc and self.proc.poll() is None:
            try: os.killpg(self.proc.pid, signal.SIGTERM) if os.name != 'nt' else self.proc.terminate()
            except Exception: pass

    def close(self):
        if self.busy and not messagebox.askyesno('Close application?', 'An operation is running. Stop it and exit?'): return
        self.stop()
        if self.soul_manager:
            self.soul_manager.close()
        self.root.destroy()


if __name__ == '__main__':
    root = tk.Tk()
    application = Application(root)
    if '--smoke-test' in sys.argv:
        root.withdraw()
        root.update()
        destination = Path(sys.argv[sys.argv.index('--smoke-test') + 1])
        import zotify
        import librespot.core
        report = dict(gui_created=True, soulseek_panel_created=hasattr(application, 'soul_panel'),
                      ffmpeg=bool(find_ffmpeg(application.settings)), ffprobe=bool(find_ffprobe(application.settings)),
                      zotify_import=True, soulseek_engine=bool((Path(os.environ['ZOTIFY_RESOURCE_ROOT']) / 'soulseek/slskd.exe').exists()))
        destination.write_text(json.dumps(report, indent=2))
        root.destroy()
        raise SystemExit(0 if all(report.values()) else 1)
    root.mainloop()
