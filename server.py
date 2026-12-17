#!/usr/bin/env python3
"""
Локальный веб-сервер для интерфейса Local Code.
Связывает веб-интерфейс (index.html) с локальной Ollama, файловой системой,
файловыми менеджерами (Thunar / Dolphin), выполнением кода и датасетом оценок.
"""

import http.server
import json
import shutil
import socketserver
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

HOST = "127.0.0.1"
PORT = 8080
OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen2.5-coder:14b"

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
FEEDBACK_FILE = DATA_DIR / "feedback.json"

# Текущее состояние рабочей директории проекта
STATE = {
    "workspace_dir": str(Path.home() / "projects" / "ai_agent"),
}
Path(STATE["workspace_dir"]).mkdir(parents=True, exist_ok=True)


def get_ram_usage_str() -> str:
    """Возвращает строку с занятой и общей оперативной памятью в Linux."""
    try:
        meminfo = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    meminfo[parts[0].rstrip(":")] = int(parts[1])
        total_gb = meminfo.get("MemTotal", 0) / (1024 * 1024)
        avail_gb = meminfo.get("MemAvailable", 0) / (1024 * 1024)
        used_gb = max(0.0, total_gb - avail_gb)
        pct = int((used_gb / total_gb) * 100) if total_gb > 0 else 0
        return f"{used_gb:.1f} / {total_gb:.1f} ГБ ({pct}%)"
    except Exception:
        return "н/д"


class LocalCodeHandler(http.server.BaseHTTPRequestHandler):
    """HTTP-обработчик для статики и API локального ИИ-агента."""

    def log_message(self, fmt: str, *args) -> None:
        print(f"[LocalCode] {self.address_string()} - {fmt % args}")

    def send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        # Раздача основного HTML-интерфейса
        if self.path in ("/", "/index.html"):
            index_path = BASE_DIR / "index.html"
            if not index_path.exists():
                self.send_json({"error": "index.html не найден"}, 404)
                return
            html = index_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        # Получение списка моделей Ollama, рабочей папки и сохранённого датасета
        if self.path == "/api/state":
            models = []
            try:
                req = urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2)
                tags_data = json.loads(req.read().decode("utf-8"))
                models = [m["name"] for m in tags_data.get("models", [])]
            except Exception:
                pass

            feedback = []
            if FEEDBACK_FILE.exists():
                try:
                    feedback = json.loads(FEEDBACK_FILE.read_text(encoding="utf-8"))
                except Exception:
                    feedback = []

            self.send_json(
                {
                    "workspace_dir": STATE["workspace_dir"],
                    "models": models,
                    "default_model": DEFAULT_MODEL,
                    "feedback_count": len(feedback),
                    "feedback": feedback,
                }
            )
            return

        self.send_json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        try:
            body = self.read_json()
        except Exception as exc:
            self.send_json({"error": f"Invalid JSON: {exc}"}, 400)
            return

        # Выбор рабочей директории через системный диалог (zenity / kdialog) или путь
        if self.path == "/api/choose-folder":
            chosen = body.get("path")
            if not chosen:
                for tool, cmd in [
                    (
                        "zenity",
                        [
                            "zenity",
                            "--file-selection",
                            "--directory",
                            "--title=Выберите папку проекта",
                        ],
                    ),
                    (
                        "kdialog",
                        ["kdialog", "--getexistingdirectory", STATE["workspace_dir"]],
                    ),
                ]:
                    if shutil.which(tool):
                        res = subprocess.run(cmd, capture_output=True, text=True)
                        if res.returncode == 0 and res.stdout.strip():
                            chosen = res.stdout.strip()
                        break

            if chosen:
                p = Path(chosen).expanduser().resolve()
                p.mkdir(parents=True, exist_ok=True)
                STATE["workspace_dir"] = str(p)

            self.send_json({"workspace_dir": STATE["workspace_dir"]})
            return

        # Открытие папки проекта в Thunar или Dolphin
        if self.path == "/api/open-fm":
            fm = body.get("fm", "thunar")
            target = (
                Path(body.get("path") or STATE["workspace_dir"]).expanduser().resolve()
            )
            target.mkdir(parents=True, exist_ok=True)
            exe = (
                fm
                if shutil.which(fm)
                else ("xdg-open" if shutil.which("xdg-open") else None)
            )
            if not exe:
                self.send_json(
                    {"ok": False, "error": f"Файловый менеджер {fm} не найден"}, 500
                )
                return

            subprocess.Popen([exe, str(target)], start_new_session=True)
            self.send_json({"ok": True, "cmd": f"{exe} {target}"})
            return

        # Сохранение кода из карточки/холста на диск и запуск во внутреннем терминале
        if self.path == "/api/run":
            code = body.get("code", "")
            filename = body.get("filename", "snippet.py")
            lang = body.get("lang", "python").lower()

            work_dir = Path(STATE["workspace_dir"])
            work_dir.mkdir(parents=True, exist_ok=True)
            file_path = work_dir / filename
            file_path.write_text(code, encoding="utf-8")

            cmd = (
                ["bash", str(file_path)]
                if lang in ("bash", "sh")
                else ["python3", str(file_path)]
            )

            t0 = time.time()
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(work_dir),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                elapsed = round(time.time() - t0, 2)
                self.send_json(
                    {
                        "ok": proc.returncode == 0,
                        "returncode": proc.returncode,
                        "stdout": proc.stdout,
                        "stderr": proc.stderr,
                        "elapsed": elapsed,
                        "file": str(file_path),
                    }
                )
            except subprocess.TimeoutExpired:
                self.send_json(
                    {
                        "ok": False,
                        "returncode": -1,
                        "stdout": "",
                        "stderr": "Таймаут выполнения (30с)",
                    },
                    408,
                )
            return

        # Запись оценок (лайк/дизлайк) в data/feedback.json для дальнейшего обучения
        if self.path == "/api/feedback":
            action = body.get("action", "upsert")
            items = []
            if FEEDBACK_FILE.exists():
                try:
                    items = json.loads(FEEDBACK_FILE.read_text(encoding="utf-8"))
                except Exception:
                    items = []

            if action == "clear":
                items = []
            elif action == "delete":
                msg_id = body.get("id")
                items = [x for x in items if x.get("id") != msg_id]
            else:
                entry = body.get("entry", {})
                msg_id = entry.get("id")
                idx = next(
                    (i for i, x in enumerate(items) if x.get("id") == msg_id), -1
                )
                if idx != -1:
                    items[idx] = entry
                else:
                    items.append(entry)

            FEEDBACK_FILE.write_text(
                json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self.send_json({"ok": True, "count": len(items), "feedback": items})
            return

        # Потоковый чат с локальной Ollama + подсчёт телеметрии токенов и скорости
        if self.path == "/api/chat":
            model = body.get("model") or DEFAULT_MODEL
            messages = body.get("messages", [])
            ollama_payload = json.dumps(
                {
                    "model": model,
                    "messages": messages,
                    "stream": True,
                }
            ).encode("utf-8")

            req = urllib.request.Request(
                f"{OLLAMA_URL}/api/chat",
                data=ollama_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )

            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            try:
                with urllib.request.urlopen(req, timeout=180) as resp:
                    for raw_line in resp:
                        if not raw_line.strip():
                            continue
                        chunk = json.loads(raw_line.decode("utf-8"))
                        if chunk.get("done"):
                            prompt_tokens = chunk.get("prompt_eval_count", 0)
                            eval_tokens = chunk.get("eval_count", 0)
                            prompt_dur_s = (
                                chunk.get("prompt_eval_duration", 1) or 1
                            ) / 1e9
                            eval_dur_s = (chunk.get("eval_duration", 1) or 1) / 1e9
                            total_dur_s = round(
                                (chunk.get("total_duration", 0) or 0) / 1e9, 2
                            )
                            chunk["telemetry"] = {
                                "model": model,
                                "total_sec": total_dur_s,
                                "prompt_tokens": prompt_tokens,
                                "prompt_tps": round(prompt_tokens / prompt_dur_s, 1)
                                if prompt_dur_s > 0
                                else 0,
                                "eval_tokens": eval_tokens,
                                "eval_tps": round(eval_tokens / eval_dur_s, 1)
                                if eval_dur_s > 0
                                else 0,
                                "ram": get_ram_usage_str(),
                            }
                        out = (json.dumps(chunk, ensure_ascii=False) + "\n").encode(
                            "utf-8"
                        )
                        self.wfile.write(out)
                        self.wfile.flush()
            except urllib.error.URLError as exc:
                err_line = (
                    json.dumps(
                        {"error": f"Нет связи с Ollama ({OLLAMA_URL}): {exc.reason}"},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                self.wfile.write(err_line.encode("utf-8"))
                self.wfile.flush()
            return

        self.send_json({"error": "Not found"}, 404)


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    print(f"Local Code запущен: http://{HOST}:{PORT}")
    print(f"Рабочая директория: {STATE['workspace_dir']}")
    server = ThreadingHTTPServer((HOST, PORT), LocalCodeHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановка сервера...")
        server.server_close()
