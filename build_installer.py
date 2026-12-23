"""重新生成 Windows 安装包：python build_installer.py

产物：
- release/MazeArena.exe          独立游戏（内置 Python 运行时与网页，双击即开）
- release/MazeArena_Setup.exe    安装包（欢迎页、文件夹选择、快捷方式、卸载入口）
"""

from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def write_web_asset() -> None:
    html = open(os.path.join(HERE, "web", "index.html"), encoding="utf-8").read()
    with open(os.path.join(HERE, "web_asset.py"), "w", encoding="utf-8") as f:
        f.write('"""自动生成的网页资源，供打包版读取（源文件 web/index.html）。"""\n')
        f.write("WEB_HTML = " + repr(html) + "\n")


def build(name: str, script: str, extra: list[str]) -> None:
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--onefile", "--windowed", "--name", name,
        "--distpath", os.path.join(HERE, "release"),
        "--workpath", os.path.join(HERE, "build_tmp"),
        *extra,
        os.path.join(HERE, script),
    ]
    print("构建", name, flush=True)
    subprocess.run(cmd, cwd=HERE, check=True)


def main() -> None:
    write_web_asset()
    build("MazeArena", "standalone.py", [
        "--add-data", os.path.join(HERE, "web", "index.html") + ";web",
        "--hidden-import", "game", "--hidden-import", "maze",
        "--hidden-import", "scoring", "--hidden-import", "protocol",
        "--hidden-import", "web_asset",
    ])
    build("MazeArena_Setup", "installer.py", [
        "--add-data", os.path.join(HERE, "release", "MazeArena.exe") + ";payload",
    ])
    print("完成：release/MazeArena_Setup.exe 与 release/MazeArena.exe")


if __name__ == "__main__":
    main()
