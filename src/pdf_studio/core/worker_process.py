"""Launch isolated PDF workers in source and frozen applications."""
import sys


_WORKERS = {
    "file_save_worker": "pdf_studio.core.file_save_worker",
    "compression_worker": "pdf_studio.core.compression_worker",
}


def worker_command(worker_name, directory):
    """Return the command for an allowlisted worker process."""
    if worker_name not in _WORKERS:
        raise ValueError(f"Unknown PDF Studio worker: {worker_name}")
    if getattr(sys, "frozen", False):
        return [sys.executable, "--pdf-studio-worker", worker_name, str(directory)]
    return [sys.executable, "-m", _WORKERS[worker_name], str(directory)]


def run_worker(worker_name, directory):
    """Dispatch an internal worker without starting the desktop interface."""
    module_name = _WORKERS.get(worker_name)
    if module_name is None:
        raise ValueError(f"Unknown PDF Studio worker: {worker_name}")
    if worker_name == "file_save_worker":
        from pdf_studio.core.file_save_worker import main
    else:
        from pdf_studio.core.compression_worker import main
    sys.argv = [module_name, str(directory)]
    return main()
