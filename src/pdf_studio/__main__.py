import sys


def main():
    if len(sys.argv) >= 4 and sys.argv[1] == "--pdf-studio-worker":
        from pdf_studio.core.worker_process import run_worker

        return run_worker(sys.argv[2], sys.argv[3])

    from pdf_studio.app import main as app_main

    return app_main()


if __name__ == "__main__":
    raise SystemExit(main())

