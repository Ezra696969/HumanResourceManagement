"""Penyimpanan data simulator ke berkas, supaya tidak kembali ke awal saat server dinyalakan ulang.

Berkasnya `data/simulator_<nama>.json` (tidak ikut git). Hapus berkas itu lalu nyalakan ulang
simulator untuk kembali ke data awal. Isi MOCK_STATE_DIR dengan string kosong untuk mematikannya.
"""
import json
import os
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request

_LOCK = threading.Lock()


def _state_file(name: str) -> Path | None:
    default = "" if os.environ.get("VERCEL") else str(Path(__file__).resolve().parent.parent / "data")
    folder = os.environ.get("MOCK_STATE_DIR", default).strip()
    return Path(folder) / f"simulator_{name}.json" if folder else None


def load_state(name: str, state: dict[str, Any]) -> None:
    """Mengisi ulang objek dict/list di `state` dari berkas; berkas rusak atau belum ada diabaikan."""
    path = _state_file(name)
    if not path or not path.exists():
        return
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[Simulator {name}] data tersimpan tidak terbaca, memakai data awal: {exc}")
        return
    for key, target in state.items():
        if type(saved.get(key)) is not type(target):
            continue
        target.clear()
        if isinstance(target, dict):
            target.update(saved[key])
        else:
            target.extend(saved[key])


def save_state(name: str, state: dict[str, Any]) -> None:
    path = _state_file(name)
    if not path:
        return
    with _LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            print(f"[Simulator {name}] data tidak bisa disimpan: {exc}")


def persist_state(app: FastAPI, name: str, state: dict[str, Any]) -> None:
    """Memuat data tersimpan sekarang, lalu menyimpannya lagi setiap ada permintaan yang mengubah data."""
    load_state(name, state)

    @app.middleware("http")
    async def save_after_change(request: Request, call_next):
        response = await call_next(request)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not request.url.path.endswith("/oauth/token"):
            save_state(name, state)
        return response
