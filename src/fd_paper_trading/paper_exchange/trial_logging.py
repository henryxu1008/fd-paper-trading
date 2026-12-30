"""Privacy boundary for the trial API process, installed after Uvicorn configuration."""
import logging


class TrialLog(logging.Filter):
    def filter(self, record):
        # Paths and query parameters occur in websocket messages, access logs
        # and exception text. Never interpolate or stringify these values.
        if record.name == "uvicorn.access":
            return False
        if record.name.startswith("uvicorn") or record.exc_info or record.exc_text or record.stack_info:
            error = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else "event"
            record.msg, record.args = "Trial runtime %s", (error,)
            record.exc_info = record.exc_text = record.stack_info = None
        return True


def install():
    # Keep a handler for otherwise unhandled application exceptions, too.
    logging.basicConfig()
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        for handler in logger.handlers:
            if not any(isinstance(item, TrialLog) for item in handler.filters):
                handler.addFilter(TrialLog())
