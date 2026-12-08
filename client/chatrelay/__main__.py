import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()  # needed for the macOS key-listener process in packaged builds
    from chatrelay.app import main

    main()
