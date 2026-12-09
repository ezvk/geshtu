"""ffmpeg wrappers, and the three traps they exist to avoid.

Every function here was written after something silently produced plausible
garbage. Read the warnings before simplifying any of them.
"""
from __future__ import annotations

import pathlib
import re
import subprocess

BYTES_PER_SEC = 32000          # 16 kHz, mono, signed 16-bit


def duration(path: pathlib.Path) -> float:
    """Duration in seconds, TOLERATING A FILE STILL BEING WRITTEN.

    A recorder only writes the size into the RIFF header when it CLOSES the
    file. While capture is running ffprobe returns the literal string "N/A",
    and float() on it raises. That crash lands in the status command, which
    means every UI polling it goes blank -- while the recording is in fact
    working perfectly. A failure in the display is the worst place to have
    one: it makes a healthy capture look dead.
    """
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True).stdout.strip()
    try:
        return float(out)
    except ValueError:
        pass
    try:
        return max(path.stat().st_size - 44, 0) / BYTES_PER_SEC
    except OSError:
        return 0.0


def level_db(path: pathlib.Path) -> float | None:
    """Mean volume. Note that ffmpeg prints this at INFO level: passing
    -loglevel quiet silently removes the very line being parsed."""
    r = subprocess.run(["ffmpeg", "-i", str(path), "-af", "volumedetect",
                        "-f", "null", "-"], capture_output=True, text=True)
    m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
    return float(m.group(1)) if m else None


def mix(tracks: list[list[pathlib.Path]], dst: pathlib.Path,
        rate: int = 16000) -> bool:
    """Concatenate the segments of each track, then MIX the tracks together.

    ⚠️ TWO DIFFERENT OPERATIONS, AND CONFUSING THEM RUINS EVERYTHING.
    Segments of one track follow each other in time, so they concatenate.
    The tracks themselves are simultaneous, so they mix. Gluing all four files
    end to end doubles the duration, halves the level and invalidates every
    timestamp -- and the result still looks like a valid recording.

    ⚠️ The caller must pass EVERY track. An earlier version iterated over a
    hardcoded list of track kinds and silently dropped a later addition: the
    audio was captured at -20.3 dB, written to disk, and then discarded at mix
    time. The per-track levels reported at stop time read the SEGMENTS, so they
    happily announced a track the rest of the chain ignored. A log that is
    truthful about one step says nothing about the next.

    ⚠️ normalize=0 is required. Without it amix divides by the number of
    inputs, so mixing a silent track into a spoken one halves the speech.
    """
    joined: list[pathlib.Path] = []
    for i, segments in enumerate(tracks):
        if not segments:
            continue
        if len(segments) == 1:
            joined.append(segments[0])
            continue
        listing = dst.parent / ("concat-%d.txt" % i)
        listing.write_text("".join("file '%s'\n" % s for s in segments))
        out = dst.parent / ("track-%d.wav" % i)
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "concat", "-safe", "0", "-i", str(listing),
                        "-ac", "1", "-ar", str(rate), str(out)], check=True)
        joined.append(out)

    if not joined:
        return False
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for j in joined:
        cmd += ["-i", str(j)]
    if len(joined) == 1:
        cmd += ["-ac", "1", "-ar", str(rate), str(dst)]
    else:
        cmd += ["-filter_complex",
                "amix=inputs=%d:duration=longest:normalize=0" % len(joined),
                "-ac", "1", "-ar", str(rate), str(dst)]
    subprocess.run(cmd, check=True)
    return True


def ensure_mixed(session, cfg, report) -> bool:
    """Produce session.mixed if it is not there yet.

    ⚠️ IT USED TO LIVE IN THE TRANSCRIPTION STAGE, which was fine only as
    long as transcription came first. Diarisation now runs before it and
    needs the same file: a helper both call keeps one place where tracks are
    mixed, and one place to get it wrong.
    """
    if session.mixed and session.mixed.exists():
        return True
    session.mixed = session.root / "mixed.wav"
    # A session whose WAV were cleared once its note was written (mp3 sink):
    # the kept MP3 IS the mix, decoded back for a reprocess.
    if not any(p.exists() for t in session.tracks for p in t.segments) \
            and session.audio and session.audio.exists():
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(session.audio), "-ac", "1", "-ar", str(cfg.rate),
                        str(session.mixed)], check=True)
        return True
    # ⚠️ EVERY track, taken from the session itself rather than from a
    # hardcoded list of kinds. Such a list went stale once and silently
    # dropped a whole track at mix time while its per-segment level was
    # still being reported as healthy.
    if not mix([t.segments for t in session.tracks], session.mixed, cfg.rate):
        report("no audio to work with")
        session.mixed = None
        return False
    return True


def silence_cuts(path: pathlib.Path, threshold: str = "-30dB",
                 minimum: float = 0.4) -> list[float]:
    """Where the speech pauses, in seconds.

    ⚠️ Slicing at a fixed interval cuts through the middle of a word and the
    ASR returns two confident halves of nothing. Cut on silence instead.
    """
    r = subprocess.run(
        ["ffmpeg", "-i", str(path), "-af",
         "silencedetect=noise=%s:d=%s" % (threshold, minimum),
         "-f", "null", "-"], capture_output=True, text=True)
    return [float(m) for m in re.findall(r"silence_end:\s*([\d.]+)", r.stderr)]


def slice_out(src: pathlib.Path, dst: pathlib.Path, start: float,
              end: float, rate: int = 16000) -> pathlib.Path:
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-ss", "%.3f" % start, "-to", "%.3f" % end, "-i", str(src),
                    "-ac", "1", "-ar", str(rate), str(dst)], check=True)
    return dst


def debut_data(f) -> int | None:
    """Offset of the PCM samples in an open WAV file, or None when the header
    holds no `data` chunk (yet: a recorder may not have written it).

    ⚠️ THE CHUNKS ARE WALKED, NOT SEARCHED. Looking for the bytes « data »
    finds them wherever they first appear -- in a LIST chunk an encoder wrote
    before the samples, the offset is wrong and the header is read as audio.
    Only the ids are trusted while walking: the size of a file still being
    recorded is not final, but the chunks before its samples are. A header
    that cannot be walked (not RIFF, a size past the end) falls back to the
    search, which is what every reader here did before. A walk that reaches
    the end of the file with no `data` met is a header still being written:
    None, not the search -- it would find « data » in a LIST chunk.

    ⚠️ KNOWN LIMIT, LEFT OPEN: a chunk whose header is written but whose body
    is not yet complete also has a size past the end. From the bytes alone
    that cannot be told from a broken size, so it still goes to the search --
    and a half-written LIST holding « data » gives a wrong offset. Answering
    None there instead would leave the live readers waiting for good on a
    broken header. Whether pw-record ever writes a LIST was not checked.
    """
    fin = f.seek(0, 2)
    f.seek(0)
    tete = f.read(12)
    if tete[:4] == b"RIFF" and tete[8:12] == b"WAVE":
        pos = 12
        while True:
            f.seek(pos)
            chunk = f.read(8)
            if len(chunk) < 8:
                if pos <= fin:
                    return None
                break
            if chunk[:4] == b"data":
                return pos + 8
            taille = int.from_bytes(chunk[4:8], "little")
            pos += 8 + taille + (taille & 1)
    f.seek(0)
    i = f.read(4096).find(b"data")
    return i + 8 if i >= 0 else None


def is_silent(path: pathlib.Path, rms_threshold: float = 120.0,
              bloc: int = 1 << 20) -> bool:
    """Guard against ASR hallucination on an empty recording.

    ⚠️ FIND THE `data` CHUNK, never assume it starts at byte 44. Different
    writers emit different header lengths; reading 13 header bytes as audio
    raised a measured RMS from 0.7 to 335 and let a silent file pass. That bug
    sat dormant for months because the wrong answer was still under the
    threshold, by luck.

    ⚠️ READ IN BLOCKS, AND STOP AS SOON AS THE ANSWER IS KNOWN. The RMS is
    under the threshold exactly when the sum of squares is under
    threshold² x samples, and that sum only grows: once a prefix reaches it,
    the file is not silent. A recording with speech is decided on its first
    megabyte; only a silent one is read to the end -- in blocks, where it used
    to be loaded whole and squared in Python, 300 MB and 150 million
    iterations for a 2 h 35 conference. Same samples as before (from the data
    chunk to the end of the file), integer arithmetic, same verdict.
    """
    import array
    import os
    try:
        f = path.open("rb")
    except OSError:
        return True
    with f:
        debut = debut_data(f)
        if debut is None:
            debut = 44
        total = (os.fstat(f.fileno()).st_size - debut) // 2
        if total <= 0:
            return True
        plafond = rms_threshold * rms_threshold * total
        f.seek(debut)
        somme = 0
        while len(brut := f.read(bloc - bloc % 2)) >= 2:
            pcm = array.array("h")
            pcm.frombytes(brut[:len(brut) - len(brut) % 2])
            somme += sum(v * v for v in pcm)
            if somme >= plafond:
                return False
    return True
