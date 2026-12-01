"""
    Copyright (C) 2023 David Gutierrez Avilés and Manuel Jesús Jiménez Navarro

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""
import logging
import os
from datetime import datetime
from typing import Any, cast


DETAILED_INFO = 15
logging.addLevelName(DETAILED_INFO, "DETAILED_INFO")


class MetaGenLogger(logging.Logger):
    """
    A logger that knows the DETAILED_INFO level, sitting between INFO and DEBUG.

    Only the two loggers built below need the method, so it lives in a subclass of
    their own and no other logger in the process is touched.
    """
    # A-11: the method was attached onto logging.Logger itself, which handed it to
    # every logger in the process, MetaGen's or not.

    def detailed_info(self, message: str, *args: Any, **kwargs: Any) -> None:
        """
        Log a message with the DETAILED_INFO level.

        :param message: The message to log.
        :type message: str
        """
        if self.isEnabledFor(DETAILED_INFO):
            self._log(DETAILED_INFO, message, args, **kwargs)


def _get_metagen_logger(name: str) -> MetaGenLogger:
    """
    Return one of MetaGen's own loggers, built as a `MetaGenLogger`.

    The logger class is swapped only around the call and restored right after, so
    loggers belonging to anybody else keep the class they would have had.

    :param name: The name of the logger.
    :type name: str
    :return: The logger, created on the first call and reused afterwards, also when it
        was first asked for by its name elsewhere.
    :rtype: MetaGenLogger
    """
    previous_class = logging.getLoggerClass()
    logging.setLoggerClass(MetaGenLogger)
    try:
        logger = logging.getLogger(name)
    finally:
        logging.setLoggerClass(previous_class)
    # A logger asked for by this name before MetaGen was imported already exists, as a
    # plain Logger, and logging hands that one back. MetaGenLogger only adds a method
    # and no state, so the existing logger becomes one and keeps its handlers and level
    # (F-51).
    if not isinstance(logger, MetaGenLogger):
        logger.__class__ = MetaGenLogger
    return cast(MetaGenLogger, logger)


def get_handler_by_name(logger: logging.Logger, name: str) -> logging.Handler | None:
    """
    Find a handler of a logger by its name.

    :param logger: The logger whose handlers are searched.
    :type logger: logging.Logger
    :param name: The name of the handler.
    :type name: str
    :return: The last handler with that name, or None if there is none.
    :rtype: logging.Handler | None
    """
    res = None
    for handler in logger.handlers:
        if handler.get_name() == name:
            res = handler
    return res

def logger_has_filehandler(logger: logging.Logger) -> bool:
    """
    Whether a logger has a file handler among its handlers.

    :param logger: The logger to check.
    :type logger: logging.Logger
    :return: True if one of its handlers is a ``logging.FileHandler``.
    :rtype: bool
    """
    for handler in logger.handlers:
        if isinstance(handler, logging.FileHandler):
            return True
    return False

def add_console_handler(logger: logging.Logger):
    """
    Add a console handler named ``console`` to a logger, at the DEBUG level, unless it already has one.

    :param logger: The logger to add the handler to.
    :type logger: logging.Logger
    """
    # Idempotent: this used to be called once per get_remote_metagen_logger(), so
    # the handlers piled up and every line was printed once per call (A-11).
    if get_handler_by_name(logger, 'console') is not None:
        return
    console_handler = logging.StreamHandler()
    console_handler.set_name('console')
    console_formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    console_handler.setFormatter(console_formatter)
    console_handler.setLevel(logging.DEBUG)
    logger.addHandler(console_handler)

def add_file_handler(logger: logging.Logger, log_dir: str) -> None:
    """
    Add a file handler to a logger, at the DEBUG level, unless it already has one. It writes to a new file,
    ``metagen_YYYYMMDD_HHMMSS.log``, in the given folder, which is created if it does not exist.

    :param logger: The logger to add the handler to.
    :type logger: logging.Logger
    :param log_dir: The folder of the log file.
    :type log_dir: str
    """
    # Idempotent for the same reason, and with a sharper one of its own: each call
    # opens a new timestamped file.
    if logger_has_filehandler(logger):
        return
    os.makedirs(log_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = os.path.join(log_dir, f"metagen_{timestamp}.log")
    file_handler = logging.FileHandler(log_file)
    file_handler.set_name('file')
    file_formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    file_handler.setFormatter(file_formatter)
    file_handler.setLevel(logging.DEBUG)
    logger.addHandler(file_handler)

def set_metagen_logger_level(level: int = logging.DEBUG):
    """
    Turn MetaGen's console output on at the given level.

    This is the configuration step: importing the package installs a NullHandler
    and nothing else, the way a library is supposed to leave the logging setup to
    whoever is using it. Calling this twice leaves one console handler, not two.

    :param level: The level to log at, DEBUG by default.
    :type level: int
    """
    logger = metagen_logger

    # Removed and rebuilt so that a second call replaces the handler instead of
    # stacking another one. Guarded: there is no console handler until the first
    # call, and this used to do None.close() (A-11).
    console = get_handler_by_name(logger, 'console')
    if console is not None:
        logger.removeHandler(console)
        console.close()

    logger.setLevel(level)
    add_console_handler(logger)


def set_metagen_logger_file_handler(log_dir:str = "metagen_logs"):
    """
    Also write MetaGen's log to a file, in a new timestamped file of the given folder; a second call adds no
    other file.

    :param log_dir: The folder of the log file, ``metagen_logs`` by default.
    :type log_dir: str
    """
    add_file_handler(metagen_logger, log_dir)

def get_remote_metagen_logger(level: int=logging.CRITICAL) -> MetaGenLogger:
    """
    Return MetaGen's remote logger, the one its parallel workers log to, set to the given level and with a
    console handler.

    :param level: The level to log at, CRITICAL by default.
    :type level: int
    :return: The logger named ``metagen_remote_logger``.
    :rtype: MetaGenLogger
    """
    logger = _get_metagen_logger('metagen_remote_logger')
    logger.setLevel(level)
    add_console_handler(logger)
    return logger


metagen_logger = _get_metagen_logger('metagen_logger')
metagen_logger.setLevel(logging.CRITICAL)

# A NullHandler and nothing else on import. Installing a StreamHandler here made
# MetaGen decide, just by being imported, where every one of its records went
# (A-11). set_metagen_logger_level() is how console output is turned on.
metagen_logger.addHandler(logging.NullHandler())
