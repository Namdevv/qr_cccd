from gui import start_gui


if __name__ == "__main__":
    gui = start_gui()
    # Run Tk mainloop in main thread (required on Windows)
    gui.root.mainloop()