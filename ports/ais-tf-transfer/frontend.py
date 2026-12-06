"""Restart the running handheld frontend after its port launcher exits."""
import os
import shutil
import subprocess
import sys
import time
from configparser import ConfigParser, Error as ConfigError
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from port_metadata import install_bundled_cover
from platform_runtime import APP, PORTS

PROC = Path('/proc')
FRONTENDS = {'emulationstatio', 'emulationstation', 'RGBox'}
LAUNCHERS = {'runemu.sh', 'runcommand.sh', 'emuelecRunEmu', 'batocera-launch'}
FRONTEND_UNITS = ('essway.service', 'emustation.service', 'emulationstation.service', 'rgbox.service', 'weston.service')
BATOCERA_INIT = '/etc/init.d/S31emulationstation'


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    started: str
    name: str


def process(pid):
    try:
        raw = (PROC / str(pid) / 'stat').read_text()
        before, _, rest = raw.rpartition(') ')
        fields = rest.split()
        if fields[0] != 'Z':
            return Process(pid, int(fields[1]), fields[19], before.split('(', 1)[1])
    except (OSError, IndexError, ValueError):
        pass
    return None


def launcher_and_frontend():
    launcher = process(os.getpid())
    node = launcher
    while node and node.parent > 1:
        parent = process(node.parent)
        if parent and parent.name in FRONTENDS:
            return node, parent
        if parent and parent.name in LAUNCHERS:
            launcher = parent
        node = parent
    frontends = [entry for item in PROC.iterdir() if item.name.isdigit()
                 if (entry := process(int(item.name))) and entry.name in FRONTENDS]
    return launcher, frontends[0] if len(frontends) == 1 else None


def process_units(pid):
    cgroup = (PROC / str(pid) / 'cgroup').read_text()
    return {part for line in cgroup.splitlines() for part in line.split(':', 2)[-1].split('/')}


def restart_command(frontend):
    groups = process_units(frontend.pid)
    for unit in FRONTEND_UNITS:
        if unit in groups and shutil.which('systemctl'):
            if unit == 'weston.service':
                config = ConfigParser(interpolation=None, strict=False)
                try:
                    config.read('/storage/.config/weston.ini')
                    entry = Path(config.get('autolaunch', 'path', fallback='')).name
                    watched = config.getboolean('autolaunch', 'watch', fallback=False)
                except (ConfigError, ValueError):
                    return None
                expected = {'RGBox', 'start_rgbox.sh'} if frontend.name == 'RGBox' else {
                    'emulationstation', 'start_es.sh'}
                if not watched or entry not in expected:
                    return None
                # Let the frontend exit while its Wayland connection still works.
                # Weston watches the launcher and systemd brings the session back.
                return ['kill', '-TERM', str(frontend.pid)]
            return ['systemctl', 'try-restart', unit]
    if frontend.name.startswith('emulationstatio') and os.access(BATOCERA_INIT, os.X_OK):
        return [BATOCERA_INIT, 'restart']
    return None


def reload_emulationstation():
    connection = HTTPConnection('127.0.0.1', 1234, timeout=3)
    try:
        connection.request('GET', '/reloadgames')
        with connection.getresponse() as response:
            return response.status == 200
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def schedule_restart(launch=None, *, refresh_cover=False):
    launcher, frontend = launcher_and_frontend()
    if not launcher or not frontend:
        print('AIS TF Transfer: no unambiguous running frontend', file=sys.stderr)
        return
    worker = ['/bin/sh', str(APP / 'launch.sh'), str(Path(__file__).resolve()),
              str(launcher.pid), launcher.started, str(frontend.pid), frontend.started]
    if launch:
        worker.append(launch)
    if refresh_cover:
        worker.append('--refresh-cover')
    if os.geteuid() == 0 and Path('/run/systemd/system').is_dir() and shutil.which('systemd-run'):
        result = subprocess.run(['systemd-run', '--quiet', '--collect',
                                 f'--unit=ais-tf-frontend-{os.getpid()}', '--', *worker],
                                check=False, timeout=8)
        if result.returncode == 0:
            return
    subprocess.Popen(worker, stdin=subprocess.DEVNULL, start_new_session=True)


def restart_after_exit(launcher_pid, launcher_start, frontend_pid, frontend_start, launch=None, *, refresh_cover=False):
    def same(pid, started):
        entry = process(pid)
        return entry if entry and entry.started == started else None

    deadline = time.monotonic() + 20
    while same(launcher_pid, launcher_start):
        if time.monotonic() >= deadline:
            print('AIS TF Transfer: frontend restart skipped, launcher still running', file=sys.stderr)
            return
        time.sleep(0.1)
    frontend = same(frontend_pid, frontend_start)
    if not frontend:
        return
    if launch:
        path = Path(launch).resolve()
        home = PORTS
        if not path.is_relative_to(home) or path.suffix.casefold() != '.sh' or not path.is_file():
            raise RuntimeError('Ports 启动脚本已失效')
        env = dict(os.environ)
        env.setdefault('XDG_RUNTIME_DIR','/var/run/0-runtime-dir')
        env.setdefault('WAYLAND_DISPLAY','wayland-1')
        runner = Path('/usr/bin/runemu.sh')
        command = [str(path)]
        if os.access(runner, os.X_OK):
            command = [str(runner), str(path), '-Pports', '--core=portmaster',
                       '--emulator=portmaster', '--controllers=']
        subprocess.run(command, cwd=path.parent, env=env, check=True)
        if not refresh_cover:
            return
    frontend = same(frontend_pid, frontend_start)
    if not frontend:
        return
    command = None
    sudo = ['sudo', '-n'] if os.geteuid() != 0 else []
    if refresh_cover:
        command = restart_command(frontend)
        if (command and command[:2] == ['systemctl', 'try-restart']
                and command[2] not in process_units(os.getpid())):
            # ES can replace the entire entry with last-played metadata on exit.
            # Publish the cover after the old instance saves and before the new one reads.
            unit = command[2]
            subprocess.run([*sudo, 'systemctl', 'stop', unit], check=True, timeout=25)
            try:
                install_bundled_cover()
            finally:
                subprocess.run([*sudo, 'systemctl', 'start', unit], check=True, timeout=25)
            return
        install_bundled_cover()
    if frontend.name.startswith('emulationstatio') and reload_emulationstation():
        print('AIS TF Transfer: EmulationStation accepted game list refresh', flush=True)
        return
    if not same(frontend_pid, frontend_start):
        return
    command = command or restart_command(frontend)
    if not command:
        print('AIS TF Transfer: no supported frontend restart command', file=sys.stderr)
        return
    command = [*sudo, *command]
    print(f'AIS TF Transfer: restarting {frontend.name} with {command}', flush=True)
    subprocess.run(command, check=True, timeout=25)


if __name__ == '__main__':
    args = sys.argv[5:]
    restart_after_exit(int(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4],
                       *(arg for arg in args if arg != '--refresh-cover'),
                       refresh_cover='--refresh-cover' in args)
