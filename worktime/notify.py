"""Desktop notification when the watchdog fails (best effort, never raises). Linux: notify-send; Windows: toast."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys


def notify(title: str, body: str) -> bool:
    if os.environ.get("WORKTIME_NO_NOTIFY"):
        return False
    try:
        if sys.platform == "win32":
            ps = shutil.which("powershell") or shutil.which("pwsh")
            if not ps:
                return False
            script = (
                "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]"
                "|Out-Null;$t=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(1);"
                "$x=$t.GetElementsByTagName('text');$x.Item(0).AppendChild($t.CreateTextNode($env:WT_T))|Out-Null;"
                "$x.Item(1).AppendChild($t.CreateTextNode($env:WT_B))|Out-Null;"
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Czas pracy')"
                ".Show([Windows.UI.Notifications.ToastNotification]::new($t))"
            )
            subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", script], timeout=15, check=False,
                           capture_output=True, env=dict(os.environ, WT_T=title, WT_B=body))
            return True
        exe = shutil.which("notify-send")
        if not exe:
            return False
        subprocess.run([exe, "-a", "Czas pracy", title, body], timeout=10, check=False, capture_output=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
