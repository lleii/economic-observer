"""Write opt-in crawler progress for the local monitor."""

from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
import time


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class CrawlerProgress:
    def __init__(self, path, names):
        self.path = Path(path)
        self.lock = Lock()
        self.state = {
            'status': 'running', 'started': timestamp(), 'updated': timestamp(), 'ended': None,
            'sources': {name: dict(phase='等待', current='', url='', done=0, total=0) for name in names},
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.write()

    def write(self):
        self.state['updated'] = timestamp()
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                prefix='.crawler-progress-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(self.state, stream, ensure_ascii=False)
        try:
            for attempt in range(4):
                try:
                    temporary.replace(self.path)
                    return
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(.05)
        finally:
            temporary.unlink(missing_ok=True)

    def report(self, source, phase, current='', url='', done=0, total=0):
        with self.lock:
            self.state['sources'][source] = dict(phase=phase, current=current, url=url, done=done, total=total)
            self.write()

    def finish(self, succeeded, message=''):
        with self.lock:
            self.state.update(status='completed' if succeeded else 'failed', ended=timestamp(), message=message)
            self.write()
