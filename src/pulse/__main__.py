"""``python -m pulse ...`` runs the same CLI as the ``pulse`` command."""

from pulse.main import app

if __name__ == "__main__":
    app(prog_name="pulse")
