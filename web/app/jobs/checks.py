"""Checks on an uploaded file before anything heavy reads it. Each returns the file's metadata
or raises `CheckError` with a message for the person who sent it."""

import json
import math
import subprocess
import zipfile
from pathlib import Path

import numpy as np
from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException
from PIL import Image
from score2video import api

MAX_MXL_UNPACKED = 100 * 1024 * 1024  # a compressed score bigger than this is not a score


class CheckError(Exception):
    pass


def _safe_xml(data: bytes | Path, name: str) -> None:
    """Refuses entity declarations and external references (XXE, billion laughs) before
    Verovio, which has no such guard, parses the file. The MusicXML DOCTYPE is fine."""
    try:
        if isinstance(data, Path):
            SafeET.parse(data)
        else:
            SafeET.fromstring(data)
    except DefusedXmlException as e:
        raise CheckError(f"{name}: o XML declara entidades ou referências externas") from e
    except SafeET.ParseError as e:
        raise CheckError(f"{name}: XML inválido ({e})") from e


def check_score(path: Path) -> tuple[dict, api.Score]:
    """The metadata, and the engraved score (the editor's pages and map come from it)."""
    if path.suffix.lower() == ".mxl":
        try:
            with zipfile.ZipFile(path) as z:
                entries = [i for i in z.infolist() if not i.is_dir()]
                if sum(i.file_size for i in entries) > MAX_MXL_UNPACKED:
                    raise CheckError("o .mxl descompactado passa de 100 MB")
                xml = [i for i in entries if i.filename.lower().endswith((".xml", ".musicxml"))]
                if not xml:
                    raise CheckError("o .mxl não tem nenhum arquivo XML dentro")
                for i in xml:
                    _safe_xml(z.read(i), i.filename)
        except zipfile.BadZipFile as e:
            raise CheckError("o .mxl não é um arquivo zip válido") from e
    else:
        _safe_xml(path, path.name)
    try:
        score = api.load_score(path)
        meta = api.info(score)
    except Exception as e:
        raise CheckError(f"o Verovio não conseguiu ler a partitura ({e})") from e
    if meta.pages == 0 or meta.measures == 0:
        raise CheckError("o Verovio não achou nenhum compasso na partitura")
    return {
        "pages": meta.pages,
        "measures": meta.measures,
        "duration": round(meta.duration, 3),
        "timemap_warning": meta.timemap_warning,
    }, score


def check_audio(path: Path, max_minutes: float) -> dict:
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(path),
            ],
            capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired as e:
        raise CheckError("o ffprobe demorou demais para ler o áudio") from e
    if out.returncode != 0:
        raise CheckError("o ffprobe não reconheceu o arquivo como áudio")
    info = json.loads(out.stdout or "{}")
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if not audio:
        raise CheckError("o arquivo não tem nenhuma faixa de áudio")
    try:
        duration = float(info.get("format", {}).get("duration") or audio[0].get("duration"))
    except (TypeError, ValueError) as e:
        raise CheckError("não deu para saber a duração do áudio") from e
    if duration <= 0:
        raise CheckError("o áudio tem duração zero")
    if duration > max_minutes * 60:
        raise CheckError(f"o áudio tem {duration / 60:.1f} min; o limite é {max_minutes:g} min")
    s = audio[0]
    return {
        "duration": round(duration, 3),
        "format": info.get("format", {}).get("format_name", ""),
        "codec": s.get("codec_name", ""),
        "sample_rate": int(s.get("sample_rate") or 0),
        "channels": int(s.get("channels") or 0),
    }


def check_art(path: Path, max_megapixels: float) -> dict:
    try:
        with Image.open(path) as img:
            w, h = img.size  # header only: nothing is decoded yet
            if w * h > max_megapixels * 1_000_000:
                raise CheckError(
                    f"a imagem tem {w * h / 1e6:.0f} megapixels; o limite é {max_megapixels:g}"
                )
            fmt = img.format or ""
            img.verify()
    except CheckError:
        raise
    except Exception as e:
        raise CheckError("não deu para ler a imagem") from e
    return {"width": w, "height": h, "format": fmt}


PEAK_RATE = 100  # waveform columns per second of audio (10 ms each)
_PEAK_SR = 8000  # the audio is decoded at this rate for the waveform only


def audio_peaks(path: Path, duration: float) -> dict:
    """The loudest sample of each 10 ms of the recording (mono), scaled to 0..255 with the
    loudest column at 255: enough to draw the waveform of the editor without the browser
    downloading and decoding the whole file."""
    try:
        out = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-nostdin", "-i", str(path),
                "-ac", "1", "-ar", str(_PEAK_SR), "-f", "f32le", "-",
            ],
            capture_output=True, timeout=120, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired as e:
        raise CheckError("o ffmpeg demorou demais para ler o áudio") from e
    if out.returncode != 0:
        raise CheckError("o ffmpeg não conseguiu decodificar o áudio")
    y = np.abs(np.frombuffer(out.stdout, np.float32))
    step = _PEAK_SR // PEAK_RATE
    columns = max(1, math.ceil(len(y) / step))
    y = np.pad(y, (0, columns * step - len(y)))
    peaks = y.reshape(columns, step).max(axis=1) if len(y) else np.zeros(1, np.float32)
    top = float(peaks.max()) or 1.0
    return {
        "rate": PEAK_RATE,
        "duration": round(duration, 3),
        "peaks": np.round(peaks / top * 255).astype(np.uint8).tolist(),
    }
