"""输出路径安全校验（跨平台，标准库实现）。

在写入用户通过 CLI 指定的文件前调用：

* 拒绝：空路径、裸设备名/Windows 保留名（NUL/CON/COM1…）、POSIX 系统目录、
  Windows 盘符根与系统目录、已存在的目录、上级是普通文件的路径；
* 提示但不阻断：路径含 ``..``、工作目录之外的绝对路径（临时目录除外）。

用法::

    import path_guard
    path_guard.ensure("report.json", "报告 JSON")   # 不通过则抛 OutputPathError
"""

from __future__ import annotations

import os
import re
import sys
import tempfile

# Windows 保留设备名（不区分大小写；带扩展名同样命中，如 NUL.txt）
_DEVICE_RE = re.compile(r"^(CON|PRN|AUX|NUL|CLOCK\$|COM[1-9]|LPT[1-9])$", re.I)

# POSIX 下不应写入的系统目录（前缀匹配）
_POSIX_SENSITIVE = (
    "/dev", "/proc", "/sys", "/etc", "/bin", "/sbin", "/usr",
    "/boot", "/lib", "/lib64", "/root",
)


class OutputPathError(ValueError):
    """输出路径被安全策略拒绝。"""


def _segments(path):
    return [s for s in re.split(r"[\\/]+", str(path)) if s]


def _basename(path):
    seg = _segments(path)
    return seg[-1] if seg else ""


def _is_device_name(path):
    # 只看最后一段，且去掉扩展名后比对；避免把普通目录名误判为设备名
    stem = _basename(path).split(".")[0]
    return bool(_DEVICE_RE.match(stem))


def _inside(path, root):
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # Windows 跨盘符
        return False


def _windows_sensitive(abs_path):
    """返回拒绝原因（空串表示不敏感）。"""
    low = abs_path.replace("/", "\\").lower()
    if re.match(r"^[a-z]:\\?$", low):
        return "盘符根目录"
    for env in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(env)
        if not root:
            continue
        root = os.path.abspath(root).replace("/", "\\").lower().rstrip("\\")
        if low == root or low.startswith(root + "\\"):
            return f"系统目录 {root}"
    return ""


def inspect(path, label="输出文件", cwd=None):
    """检查输出路径，返回 dict：ok/resolved/error/warnings。

    只做判定，不创建目录、不写文件、不产生任何磁盘残留。
    """
    raw = str(path or "").strip()
    result = {"ok": True, "label": label, "resolved": "",
              "error": "", "warnings": []}
    if not raw:
        result.update(ok=False, error=f"{label}路径为空")
        return result
    if _is_device_name(raw):
        result.update(ok=False,
                      error=f"拒绝写入裸设备名/保留名（{raw}），请改用普通文件名")
        return result

    absolute = os.path.abspath(os.path.expanduser(raw))
    result["resolved"] = absolute

    if os.name == "nt":
        why = _windows_sensitive(absolute)
        if why:
            result.update(ok=False, error=f"拒绝写入{why}：{absolute}")
            return result
    else:
        if absolute == "/":
            result.update(ok=False, error="拒绝写入根目录 /")
            return result
        for prefix in _POSIX_SENSITIVE:
            if absolute == prefix or absolute.startswith(prefix + "/"):
                result.update(ok=False, error=f"拒绝写入系统目录 {prefix}：{absolute}")
                return result

    if os.path.isdir(absolute):
        result.update(ok=False, error=f"输出路径是目录，无法写入文件：{absolute}")
        return result
    parent = os.path.dirname(absolute) or "."
    if os.path.exists(parent) and not os.path.isdir(parent):
        result.update(ok=False, error=f"输出路径的上级不是目录：{parent}")
        return result

    if ".." in _segments(raw):
        result["warnings"].append("路径包含 ..，将按解析后的绝对路径写入，请确认目标位置")

    base_cwd = os.path.abspath(cwd or os.getcwd())
    try:
        temp_root = os.path.abspath(tempfile.gettempdir())
        in_temp = _inside(absolute, temp_root)
    except Exception:
        in_temp = False
    if os.path.isabs(os.path.expanduser(raw)) and not _inside(absolute, base_cwd) and not in_temp:
        result["warnings"].append(
            f"输出路径在工作目录之外：{absolute}（请确认写权限与预期位置）")
    return result


def ensure(path, label="输出文件", cwd=None):
    """校验并返回解析后的绝对路径；拒绝时抛 OutputPathError，提示写入 stderr。"""
    result = inspect(path, label=label, cwd=cwd)
    for warning in result["warnings"]:
        print(f"# 提示：{warning}", file=sys.stderr)
    if not result["ok"]:
        raise OutputPathError(result["error"])
    return result["resolved"]
