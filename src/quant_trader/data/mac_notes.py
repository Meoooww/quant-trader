"""Read a uniquely selected Apple Note through the supported scripting interface."""
import subprocess
import sys


SCRIPT = '''on run argv
    set wantedID to item 1 of argv
    set wantedName to item 2 of argv
    set wantedFolder to item 3 of argv
    set wantedAccount to item 4 of argv
    tell application "/System/Applications/Notes.app"
        set matches to {}
        repeat with sourceAccount in accounts
            if wantedAccount is "" or name of sourceAccount is wantedAccount then
                if wantedID is not "" then
                    set candidates to every note of sourceAccount whose id is wantedID
                else
                    set candidates to every note of sourceAccount whose name is wantedName
                end if
                repeat with candidate in candidates
                    if wantedFolder is "" or name of container of candidate is wantedFolder then
                        set end of matches to contents of candidate
                    end if
                end repeat
            end if
        end repeat
        if (count of matches) is 0 then error "MAC_NOTES_NOT_FOUND"
        if (count of matches) is not 1 then error "MAC_NOTES_AMBIGUOUS"
        set targetNote to item 1 of matches
        if password protected of targetNote then error "MAC_NOTES_LOCKED"
        return plaintext of targetNote
    end tell
end run
'''


def read_note(settings):
    if not settings.has_content:
        raise ValueError("请在 mac_notes 中填写 note_id 或 note_name")
    if sys.platform != "darwin":
        raise ValueError("mac备忘录读取需要 macOS")
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", SCRIPT, "--", settings.note_id, settings.note_name,
             settings.folder, settings.account],
            capture_output=True, text=True, timeout=30,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("mac备忘录读取超时，请检查自动化授权与 Notes 状态") from None
    if result.returncode:
        errors = {"MAC_NOTES_NOT_FOUND": "找不到指定备忘录",
                  "MAC_NOTES_AMBIGUOUS": "备忘录匹配不唯一，请补充账户、文件夹或使用 note_id",
                  "MAC_NOTES_LOCKED": "指定备忘录受密码保护，无法读取",
                  "-1743": "未获备忘录自动化权限，请在系统设置的隐私与安全性中授权",
                  "-10827": "当前 macOS 会话无法访问 Notes 应用（-10827），请在已登录的 Mac 终端重试"}
        for marker, message in errors.items():
            if marker in result.stderr:
                raise ValueError(message)
        raise ValueError("mac备忘录读取失败，请检查 Notes 状态和自动化权限")
    body = result.stdout.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not body:
        raise ValueError("指定备忘录没有可推送的文字正文")
    return body
