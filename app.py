"""
Servicio de fingerprinting de audio para detectar intro/créditos
en episodios de series, similar a como lo hace IntroSkipper (Jellyfin)
y, conceptualmente, Netflix.

Requiere en el sistema:
  - ffmpeg
  - fpcalc (paquete libchromaprint-tools / chromaprint-tools)

Instalación en Debian/Ubuntu:
  sudo apt-get install ffmpeg libchromaprint-tools

Ejecutar:
  pip install -r requirements.txt
  python app.py

Endpoints:
  POST /analyze
    body: { "episode_url": str, "series_id": str, "season": int, "episode_id": str }
    -> descarga/extrae audio, genera fingerprint, lo compara contra otros
       episodios ya analizados de la misma serie+temporada, guarda y
       devuelve los timestamps de intro/créditos si ya se pueden calcular.

  GET /segments/<series_id>/<season>/<episode_id>
    -> devuelve los timestamps ya calculados (o status "pending"/"not_found").
"""

import os
import sqlite3
import subprocess
import tempfile
import json
import re
from flask import Flask, request, jsonify

import numpy as np

app = Flask(__name__)

DB_PATH = os.path.join(os.path.dirname(__file__), "fingerprints.db")

# Duración (en segundos) de cabeza y cola de cada episodio que se analiza.
# La intro casi siempre cae dentro de los primeros HEAD_SECONDS.
# Los créditos casi siempre caen dentro de los últimos TAIL_SECONDS.
HEAD_SECONDS = 300  # 5 min
TAIL_SECONDS = 300  # 5 min

# Umbral de distancia de Hamming (de 32 bits) para considerar que dos
# frames de fingerprint "coinciden". Cuanto más bajo, más estricto.
MATCH_DISTANCE_THRESHOLD = 10

# Mínimo de frames consecutivos coincidentes para considerar que es
# un segmento real (evita falsos positivos de coincidencias cortas).
MIN_MATCH_FRAMES = 20

# Rango de desplazamiento (en frames) que se prueba al alinear dos
# fingerprints entre sí.
MAX_OFFSET_FRAMES = 300


# --------------------------------------------------------------------------
# Base de datos
# --------------------------------------------------------------------------

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS fingerprints (
            series_id TEXT NOT NULL,
            season INTEGER NOT NULL,
            episode_id TEXT NOT NULL,
            head_fp TEXT NOT NULL,
            head_duration REAL NOT NULL,
            tail_fp TEXT NOT NULL,
            tail_duration REAL NOT NULL,
            PRIMARY KEY (series_id, season, episode_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS skip_segments (
            series_id TEXT NOT NULL,
            season INTEGER NOT NULL,
            episode_id TEXT NOT NULL,
            intro_start REAL,
            intro_end REAL,
            credits_start REAL,
            credits_end REAL,
            PRIMARY KEY (series_id, season, episode_id)
        )
        """
    )
    return conn


# --------------------------------------------------------------------------
# Extracción de audio + fingerprint
# --------------------------------------------------------------------------

def extract_audio_segment(source_url: str, out_wav: str, start: float = None, duration: float = None,
                           from_end: float = None):
    """Extrae un segmento de audio del stream/archivo a un wav mono 16k."""
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]

    if from_end is not None:
        cmd += ["-sseof", f"-{from_end}"]
    elif start is not None:
        cmd += ["-ss", str(start)]

    cmd += ["-i", source_url]

    if duration is not None:
        cmd += ["-t", str(duration)]

    cmd += ["-ac", "1", "-ar", "16000", "-vn", out_wav]

    subprocess.run(cmd, check=True, timeout=180)


def run_fpcalc(wav_path: str):
    """Corre fpcalc y devuelve (fingerprint: np.array[int64], duration: float)."""
    result = subprocess.run(
        ["fpcalc", "-raw", "-length", "0", wav_path],
        capture_output=True, text=True, check=True, timeout=120
    )
    out = result.stdout

    duration_match = re.search(r"DURATION=(\d+)", out)
    fp_match = re.search(r"FINGERPRINT=([\d,\-]+)", out)

    if not duration_match or not fp_match:
        raise RuntimeError(f"No se pudo parsear la salida de fpcalc: {out}")

    duration = float(duration_match.group(1))
    fp = np.array([int(x) for x in fp_match.group(1).split(",")], dtype=np.uint32)
    return fp, duration


# --------------------------------------------------------------------------
# Comparación de fingerprints (búsqueda del segmento común)
# --------------------------------------------------------------------------

_POPCOUNT_TABLE = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


def popcount32(arr: np.ndarray) -> np.ndarray:
    """Popcount vectorizado de un array uint32."""
    b0 = arr & 0xFF
    b1 = (arr >> 8) & 0xFF
    b2 = (arr >> 16) & 0xFF
    b3 = (arr >> 24) & 0xFF
    return (_POPCOUNT_TABLE[b0] + _POPCOUNT_TABLE[b1] +
            _POPCOUNT_TABLE[b2] + _POPCOUNT_TABLE[b3]).astype(np.int32)


def find_matching_segment(fp_a: np.ndarray, fp_b: np.ndarray):
    """
    Busca el tramo más largo donde fp_a y fp_b coinciden (para algún
    desplazamiento entre ambas). Devuelve (start_a, end_a, start_b, end_b)
    en índices de frame, o None si no encuentra nada suficientemente largo.
    """
    best = None  # (length, offset, start_idx_in_a)

    for offset in range(-MAX_OFFSET_FRAMES, MAX_OFFSET_FRAMES + 1):
        if offset >= 0:
            a = fp_a[offset:]
            b = fp_b[: len(a)]
            base_a = offset
        else:
            b = fp_b[-offset:]
            a = fp_a[: len(b)]
            base_a = 0

        n = min(len(a), len(b))
        if n < MIN_MATCH_FRAMES:
            continue
        a = a[:n]
        b = b[:n]

        dists = popcount32(a ^ b)
        matches = dists < MATCH_DISTANCE_THRESHOLD

        # buscar la corrida (run) de True más larga
        run_len = 0
        run_start = 0
        best_len = 0
        best_start = 0
        for i, m in enumerate(matches):
            if m:
                if run_len == 0:
                    run_start = i
                run_len += 1
                if run_len > best_len:
                    best_len = run_len
                    best_start = run_start
            else:
                run_len = 0

        if best_len > (best[0] if best else 0):
            best = (best_len, offset, base_a + best_start)

    if best is None or best[0] < MIN_MATCH_FRAMES:
        return None

    length, offset, start_a = best
    end_a = start_a + length
    start_b = start_a - offset
    end_b = start_b + length
    return start_a, end_a, start_b, end_b


def frames_to_seconds(frame_idx: int, fingerprint_len: int, duration: float) -> float:
    if fingerprint_len == 0:
        return 0.0
    frame_duration = duration / fingerprint_len
    return round(frame_idx * frame_duration, 2)


# --------------------------------------------------------------------------
# Rutas
# --------------------------------------------------------------------------

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@app.route("/analyze", methods=["POST"])
def analyze():
    data = request.get_json(force=True)
    episode_url = data["episode_url"]
    series_id = str(data["series_id"])
    season = int(data["season"])
    episode_id = str(data["episode_id"])

    with tempfile.TemporaryDirectory() as tmp:
        head_wav = os.path.join(tmp, "head.wav")
        tail_wav = os.path.join(tmp, "tail.wav")

        extract_audio_segment(episode_url, head_wav, start=0, duration=HEAD_SECONDS)
        extract_audio_segment(episode_url, tail_wav, from_end=TAIL_SECONDS)

        head_fp, head_dur = run_fpcalc(head_wav)
        tail_fp, tail_dur = run_fpcalc(tail_wav)

    conn = get_db()
    conn.execute(
        """
        INSERT INTO fingerprints (series_id, season, episode_id, head_fp, head_duration, tail_fp, tail_duration)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(series_id, season, episode_id) DO UPDATE SET
            head_fp=excluded.head_fp, head_duration=excluded.head_duration,
            tail_fp=excluded.tail_fp, tail_duration=excluded.tail_duration
        """,
        (series_id, season, episode_id,
         json.dumps(head_fp.tolist()), head_dur,
         json.dumps(tail_fp.tolist()), tail_dur),
    )
    conn.commit()

    # Buscar otro episodio de la misma serie+temporada para comparar
    ref = conn.execute(
        """
        SELECT episode_id, head_fp, head_duration, tail_fp, tail_duration
        FROM fingerprints
        WHERE series_id=? AND season=? AND episode_id != ?
        LIMIT 1
        """,
        (series_id, season, episode_id),
    ).fetchone()

    if ref is None:
        conn.close()
        return jsonify({
            "status": "pending",
            "message": "Guardado. Se necesita al menos un episodio más de la misma temporada para poder comparar."
        })

    ref_episode_id, ref_head_fp_json, ref_head_dur, ref_tail_fp_json, ref_tail_dur = ref
    ref_head_fp = np.array(json.loads(ref_head_fp_json), dtype=np.uint32)
    ref_tail_fp = np.array(json.loads(ref_tail_fp_json), dtype=np.uint32)

    intro_match = find_matching_segment(head_fp, ref_head_fp)
    credits_match = find_matching_segment(tail_fp, ref_tail_fp)

    intro_start = intro_end = credits_start = credits_end = None

    if intro_match:
        start_a, end_a, start_b, end_b = intro_match
        intro_start = frames_to_seconds(start_a, len(head_fp), head_dur)
        intro_end = frames_to_seconds(end_a, len(head_fp), head_dur)
        ref_intro_start = frames_to_seconds(start_b, len(ref_head_fp), ref_head_dur)
        ref_intro_end = frames_to_seconds(end_b, len(ref_head_fp), ref_head_dur)
    else:
        ref_intro_start = ref_intro_end = None

    if credits_match:
        start_a, end_a, start_b, end_b = credits_match
        tail_offset_a = tail_dur - HEAD_SECONDS if tail_dur < TAIL_SECONDS else 0
        # el segmento de "cola" se extrajo desde el final, así que el
        # timestamp real de "inicio de créditos" se calcula desde el final
        credits_start = round(head_dur * 0 + (tail_dur - frames_to_seconds(start_a, len(tail_fp), tail_dur)), 2)
        credits_end = round(tail_dur - frames_to_seconds(end_a, len(tail_fp), tail_dur), 2)
        ref_credits_start = round(ref_tail_dur - frames_to_seconds(start_b, len(ref_tail_fp), ref_tail_dur), 2)
    else:
        ref_credits_start = None

    # Guardar segmento para el episodio recién analizado
    conn.execute(
        """
        INSERT INTO skip_segments (series_id, season, episode_id, intro_start, intro_end, credits_start, credits_end)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(series_id, season, episode_id) DO UPDATE SET
            intro_start=excluded.intro_start, intro_end=excluded.intro_end,
            credits_start=excluded.credits_start, credits_end=excluded.credits_end
        """,
        (series_id, season, episode_id, intro_start, intro_end, credits_start, None),
    )

    # Si el episodio de referencia todavía no tenía segmento guardado, lo completamos también
    conn.execute(
        """
        INSERT INTO skip_segments (series_id, season, episode_id, intro_start, intro_end, credits_start, credits_end)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(series_id, season, episode_id) DO UPDATE SET
            intro_start=COALESCE(skip_segments.intro_start, excluded.intro_start),
            intro_end=COALESCE(skip_segments.intro_end, excluded.intro_end),
            credits_start=COALESCE(skip_segments.credits_start, excluded.credits_start)
        """,
        (series_id, season, ref_episode_id, ref_intro_start, ref_intro_end, ref_credits_start, None),
    )
    conn.commit()
    conn.close()

    return jsonify({
        "status": "ok" if (intro_match or credits_match) else "no_match",
        "introStart": intro_start,
        "introEnd": intro_end,
        "creditsStart": credits_start,
        "creditsEnd": None,
    })


@app.route("/segments/<series_id>/<int:season>/<episode_id>", methods=["GET"])
def get_segments(series_id, season, episode_id):
    conn = get_db()
    row = conn.execute(
        """
        SELECT intro_start, intro_end, credits_start, credits_end
        FROM skip_segments WHERE series_id=? AND season=? AND episode_id=?
        """,
        (series_id, season, episode_id),
    ).fetchone()
    conn.close()

    if row is None:
        return jsonify({"status": "not_found"}), 404

    intro_start, intro_end, credits_start, credits_end = row
    return jsonify({
        "status": "ok",
        "introStart": intro_start,
        "introEnd": intro_end,
        "creditsStart": credits_start,
        "creditsEnd": credits_end,
    })


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
