"""Append-only event log."""


class AuditLog:
    def __init__(self, path: str = None) -> None:
        self.path = path

    def write(self, event: str, **fields) -> None:
        if not self.path:
            return
        parts = [f'"event": "{event}"']
        parts += [f'"{key}": "{value}"' for key, value in fields.items()]
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write("{" + ", ".join(parts) + "}\n")
