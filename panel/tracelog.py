"""One line in the service log for a failure that must not stop its caller (audit N-13). No other imports, so every module can use it."""
import sys


def swallowed(where, exc):
    """Write 'swallowed in <where>: <ExceptionName>: <first 160 characters of the message>' to the service log (journal). Never raises."""
    try:
        print("swallowed in %s: %s: %s" % (where, type(exc).__name__, str(exc)[:160]), file=sys.stderr, flush=True)
    except Exception:                       # even printing failed: nothing more can be done
        pass
