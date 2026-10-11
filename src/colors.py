"""Simple ANSI colors for terminal output (works on modern Windows terminals)."""

class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"

    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    WHITE = "\033[37m"

    @staticmethod
    def enable_windows():
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception:
            pass


def info(msg: str) -> str:
    return f"{C.CYAN}{msg}{C.RESET}"


def ok(msg: str) -> str:
    return f"{C.GREEN}{msg}{C.RESET}"


def warn(msg: str) -> str:
    return f"{C.YELLOW}{msg}{C.RESET}"


def err(msg: str) -> str:
    return f"{C.RED}{msg}{C.RESET}"


def title(msg: str) -> str:
    return f"{C.BOLD}{C.WHITE}{msg}{C.RESET}"


def dim(msg: str) -> str:
    return f"{C.DIM}{msg}{C.RESET}"
