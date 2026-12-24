"""PM2 entry point for LifeLog Mail Engine."""

import logging
import signal
from threading import Event

from app.config.logging import configure_logging
from app.mail.security import cipher
from app.mail.worker import interval, run_once


def main():
    configure_logging()
    cipher()
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    logging.info("LifeLog Mail worker started, interval=%ds", interval())
    while not stop.is_set():
        try:
            if not run_once():
                stop.wait(2)
        except Exception:
            logging.error("Mail worker database or transaction failure")
            stop.wait(10)


if __name__ == "__main__":
    main()
