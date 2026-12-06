"""Progress shared by the handheld worker and a browser request."""
from contextvars import ContextVar


class Progress:
    def __init__(self):
        self.state = ('正在处理', 0, None)

    def set(self, label, done=0, total=None):
        self.state = (label, done, total)


current = ContextVar('operation_progress', default=None)


def progress(label, done=0, total=None):
    operation = current.get()
    if operation is not None:
        operation.set(label, done, total)
