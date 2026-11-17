"""Soulseek controls for the portable Python interface."""
import threading
import tkinter as tk
from tkinter import ttk
from pathlib import Path
import os
import subprocess

from soulseek import SoulseekManager, SoulseekError


class SoulseekPanel:
    def __init__(self, app, parent):
        self.app = app
        self.status = tk.StringVar(value='Disconnected')
        self.username = tk.StringVar()
        self.password = tk.StringVar()
        self.query = tk.StringVar()
        self.transfers = {}
        self.buttons = []
        self.container = getattr(parent, 'content', parent)
        app.label(self.container, 'Soulseek', 20, bold=True).pack(anchor='w')
        connection = app.pane(self.container)
        for title, variable in [('Username', self.username), ('Password', self.password)]:
            app.label(connection, title).pack(anchor='w')
            entry = app.entry(connection, variable)
            if title == 'Password':
                entry.configure(show='•')
            entry.pack(fill='x', pady=(4, 8))
        controls = tk.Frame(connection, bg=connection.cget('bg'))
        controls.pack(fill='x')
        self.button(controls, 'Connect', self.connect)
        self.button(controls, 'Disconnect', lambda: self.action('soul_disconnect'))
        self.button(controls, 'Verify Engine', lambda: self.action('soul_start'))
        tk.Label(connection, textvariable=self.status, bg=connection.cget('bg'), fg='#aab6c5', wraplength=760, justify='left').pack(anchor='w', pady=8)
        app.label(connection, 'Enter Soulseek credentials here for this session. Shared folders are empty.', 10).pack(anchor='w')
        search = app.pane(self.container)
        app.entry(search, self.query).pack(fill='x')
        row = tk.Frame(search, bg=search.cget('bg')); row.pack(fill='x', pady=7)
        self.button(row, 'Search', lambda: self.action('soul_search', query=self.query.get()))
        self.button(row, 'Stop Search', lambda: self.action('soul_stop_search'))
        self.button(row, 'Download Selected', self.download)
        self.results = ttk.Treeview(search, columns=('title','peer','format','size'), show='headings', height=7)
        for column, width in [('title',300),('peer',140),('format',60),('size',90)]:
            self.results.heading(column, text=column.title())
            self.results.column(column, width=width)
        self.results.pack(fill='both', expand=True)
        transfers = app.pane(self.container)
        app.label(transfers, 'Transfers', 14, bold=True).pack(anchor='w')
        self.jobs = ttk.Treeview(transfers, columns=('title','state','progress'), show='headings', height=6)
        for column in ['title','state','progress']:
            self.jobs.heading(column, text=column.title())
        self.jobs.pack(fill='both', expand=True)
        row = tk.Frame(transfers, bg=transfers.cget('bg')); row.pack(fill='x', pady=7)
        self.button(row, 'Cancel Selected', lambda: self.selected_action('soul_cancel'))
        self.button(row, 'Retry Selected', lambda: self.selected_action('soul_retry'))
        self.button(row, 'Show Saved File', self.reveal)
        self.detail = tk.StringVar()
        tk.Label(transfers, textvariable=self.detail, bg=transfers.cget('bg'), fg='#aab6c5', wraplength=760, justify='left').pack(anchor='w')
        self.jobs.bind('<<TreeviewSelect>>', self.show_detail)

    def button(self, parent, text, command):
        button = self.app.btn(parent, text, command)
        button.pack(side='left', padx=(0,8))
        self.buttons.append(button)

    def connect(self):
        username, password = self.username.get(), self.password.get()
        self.password.set('')
        self.action('soul_connect', username=username, password=password)

    def action(self, action, **extra):
        if self.app.soul_busy:
            return
        self.app.soul_busy = True
        self.app.push('soul_busy', True)
        def work():
            try:
                if self.app.soul_manager is None:
                    self.app.soul_manager = SoulseekManager(lambda state: self.app.push('soulstate', state))
                self.app.soul_manager.handle(dict(action=action, **extra), self.app.output_var_value)
            except SoulseekError as error:
                self.app.push('soul_error', str(error))
            except Exception:
                self.app.push('soul_error', 'Soulseek operation failed. Reconnect and try again.')
            finally:
                self.app.push('soul_busy', False)
        # Read Tk variables on the UI thread before dispatching.
        self.app.output_var_value = self.app.output_var.get()
        threading.Thread(target=work, daemon=True).start()

    def download(self):
        selected = self.results.selection()
        if selected:
            self.action('soul_download', result_id=selected[0])

    def selected_action(self, action):
        selected = self.jobs.selection()
        if selected:
            self.action(action, job_id=selected[0])

    @staticmethod
    def update_rows(tree, rows):
        identifiers = set()
        for identifier, values in rows:
            identifiers.add(identifier)
            if tree.exists(identifier):
                tree.item(identifier, values=values)
            else:
                tree.insert('', 'end', iid=identifier, values=values)
        for identifier in tree.get_children():
            if identifier not in identifiers:
                tree.delete(identifier)

    def render(self, state):
        text = state['state'].capitalize()
        if state.get('username'):
            text += ' · ' + state['username']
        if state.get('running') and state['state'] == 'disconnected':
            text += ' · Bundled engine ready'
        if state.get('error'):
            text += ' · ' + state['error']
        self.status.set(text)
        self.update_rows(self.results, [(r['id'], (r['title'],r['username'],r['format'],f"{r['size']/1_000_000:.1f} MB")) for r in state['results']])
        self.transfers = {job['id']:job for job in state['transfers']}
        self.update_rows(self.jobs, [(job['id'],(job['title'],job['state'],f"{job['percent']:.0f}%" if job.get('percent') is not None and job['state'] == 'downloading' else job['detail'])) for job in state['transfers']])
        self.show_detail()

    def show_detail(self, event=None):
        selected = self.jobs.selection()
        if selected and selected[0] in self.transfers:
            job = self.transfers[selected[0]]
            self.detail.set(job['detail'] + ('\n' + job['saved_path'] if job.get('saved_path') else ''))

    def reveal(self):
        selected = self.jobs.selection()
        job = self.transfers.get(selected[0]) if selected else None
        if job and job.get('saved_path') and Path(job['saved_path']).is_file():
            path = str(Path(job['saved_path']).resolve())
            if os.name == 'nt':
                subprocess.Popen(['explorer.exe', '/select,', path])
            else:
                subprocess.Popen(['open', '-R', path])
