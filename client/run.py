# Entry point for running from source (python run.py) and for PyInstaller builds.
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from chatrelay.app import main

    main()
