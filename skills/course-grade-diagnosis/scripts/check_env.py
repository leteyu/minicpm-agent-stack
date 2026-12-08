#!/usr/bin/env python3
"""技能环境自检：确认脚本可见、可读、依赖可用。只用标准库，不联网、不写文件。"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEED = ["stats.py", "generate_docx.py", "dashboard.py", "diagnostics.py", "learners.py",
        "knowledge.py", "previous.py", "process.py", "syllabus.py", "path_guard.py"]


def main():
    print(f"技能目录: {ROOT}")
    print(f"Python: {sys.version.split()[0]}")
    problems = []
    for n in NEED:
        p = os.path.join(ROOT, "scripts", n)
        if not os.path.isfile(p):
            problems.append(f"找不到脚本: scripts/{n}")
        elif not os.access(p, os.R_OK):
            problems.append(f"无读取权限: scripts/{n}（可执行 chmod 644 scripts/*.py）")
    if not os.path.isdir(os.path.join(ROOT, "references")):
        problems.append("找不到 references/ 目录")
    if sys.version_info < (3, 8):
        problems.append("Python 版本过低，需要 3.8 及以上")
    for mod, what in (("docx", "python-docx（缺失则降级为最小 docx）"),
                      ("matplotlib", "matplotlib（缺失则报告不含图表）"),
                      ("openpyxl", "openpyxl（读 xlsx 需要；csv 不需要）")):
        if importlib.util.find_spec(mod) is None:
            print(f"提示: 未安装 {what}")
    if problems:
        print("环境异常:")
        for x in problems:
            print("  - " + x)
        sys.exit(1)
    print("环境正常 ✓")


if __name__ == "__main__":
    main()
