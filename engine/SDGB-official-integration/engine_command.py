import sys
from pathlib import Path
def python_command(arguments):
    return ([str(Path(sys.executable).with_name('SDGBEngine.exe')),'--engine-cli',*arguments] if getattr(sys,'frozen',False) else [sys.executable,'-X','utf8',*arguments])
