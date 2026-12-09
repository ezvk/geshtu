"""Who spoke when, and attaching that to what was said.

Two models do the work: one cuts the audio into speech turns, the other gives
each turn a voice print which is then clustered. diarisation.py runs them on
the NPU through OpenVINO (the default); sherpa-onnx, on the CPU, is the
fallback when that path is missing or fails. This stage runs one of them and
folds the answer back into the transcript.

⚠️ THE SHERPA FALLBACK RUNS ON THE CPU, and that was not a preference. sherpa-onnx goes through
onnxruntime, whose nixpkgs build carries no OpenVINO provider: neither the
NPU nor the GPU is reachable from it. An OpenVINO conversion of the same two
models exists (FluidInference/speaker-diarization-ov) with FIXED input shapes
-- which is precisely what the NPU needs, and precisely what the embeddings
model lacked -- but it ships weights only; the sliding window, the
binarisation and the clustering would all have to be rewritten. Measure the
CPU first, port when the measurement says it is worth it.

Measured on a Core Ultra X7 358H, 67 s of speech:

    1 thread   8.34 s   RTF 0.125
    4 threads  4.09 s   RTF 0.061      <- chosen
    8 threads  3.62 s   RTF 0.054

Four threads halve it; eight add 11% for twice the cores. An hour of meeting
costs about 3 min 40.

⚠️ THE NUMBER OF SPEAKERS IS NOT KNOWN IN ADVANCE, so clustering is driven by
a threshold rather than a count. Too low and one person becomes three; too
high and a meeting collapses into one speaker. ⚠️ ONE KEY, TWO DEFAULTS:
[diarisation] threshold defaults to 0.9 for the OpenVINO path and to 0.5
(sherpa's upstream default) for the fallback -- the two scales are not known
to be the same, so a value set in the config is read by both.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess

from geshtu import audio
from geshtu.models import Turn

LIGNE = re.compile(r"^\s*([\d.]+)\s*--\s*([\d.]+)\s+(\S+)\s*$")


class Diarise:
    name = "diarise"
    requires = ()
    provides = ("turns",)

    def run(self, session, cfg, report) -> None:
        if not audio.ensure_mixed(session, cfg, report):
            return
        opts = cfg.raw.get("diarisation", {})
        models = os.environ.get("GESHTU_DIARISATION")
        moteur = opts.get("engine", "openvino")

        # ⚠️ NOTHING FOUND IS NOT A FAILURE. A silent recording gives no turn;
        # that used to send it through sherpa as well, a CPU pass -- with the
        # fan -- to find nothing again. Only an unavailable or failed OpenVINO
        # path (None) falls back.
        tours = None
        if moteur == "openvino" and models:
            tours = self._openvino(session, models, opts, report)
        if tours is None:
            tours = self._sherpa(session, models, opts, report)
        if not tours:
            return

        noms = {}
        for _, _, qui in tours:
            noms.setdefault(qui, "Speaker %d" % (len(noms) + 1))
        report("%d turns, %d speakers" % (len(tours), len(noms)))
        session.turns = [Turn(d, f, noms[q]) for d, f, q in tours]

    # ------------------------------------------------------------ backends
    def _openvino(self, session, models, opts, report):
        """⚠️ THE FAST ONE, AND ALSO THE QUIET ONE. 6.5 s against 128 s for the
        CPU tool on a 30-minute meeting, with the fan untouched. None when it
        cannot run or failed; [] when it ran and found nobody speaking."""
        if not os.path.exists(os.path.join(models, "segmentation.xml")):
            return None
        try:
            from geshtu import diarisation
        except ImportError as exc:
            report("openvino diarisation unavailable: %s" % exc)
            return None
        try:
            return diarisation.analyse(
                session.mixed, models,
                seuil=opts.get("threshold", 0.9),
                device=opts.get("device", "NPU"),
                locuteurs=(session.locuteurs or opts.get("speakers")),
                trace=report)
        except Exception as exc:                          # noqa: BLE001
            # ⚠️ ON RETOMBE PLUTOT QUE D ECHOUER : la diarisation est un
            # agrement, la transcription est le produit. Perdre l une ne doit
            # pas coûter l autre.
            report("openvino diarisation failed (%s) -- trying the CPU tool" % exc)
            return None

    def _sherpa(self, session, models, opts, report):
        """Le temoin : l outil qui a servi de reference pendant le portage.
        Plus lent, entierement CPU, mais il livre la chaine complete."""
        binary = shutil.which("sherpa-onnx-offline-speaker-diarization")
        if not models or not binary:
            report("diarisation unavailable (no models or no sherpa-onnx)")
            return []
        if not os.path.exists(os.path.join(models, "segmentation.onnx")):
            return []
        cmd = [
            binary,
            "--segmentation.pyannote-model=%s/segmentation.onnx" % models,
            "--embedding.model=%s/embedding.onnx" % models,
            "--segmentation.num-threads=%d" % opts.get("threads", 4),
            "--embedding.num-threads=%d" % opts.get("threads", 4),
            # ⚠️ LE DEFAUT AMONT EST 0.5, et plus grand veut dire MOINS de
            # groupes. Un commentaire precedent disait l inverse.
            "--clustering.cluster-threshold=%s" % opts.get("threshold", 0.5),
            str(session.mixed),
        ]
        report("diarising with sherpa-onnx (CPU)")
        out = subprocess.run(cmd, capture_output=True, text=True)
        tours, noms = [], {}
        for ligne in out.stdout.splitlines():
            m = LIGNE.match(ligne)
            if m:
                qui = noms.setdefault(m.group(3), len(noms))
                tours.append((float(m.group(1)), float(m.group(2)), qui))
        if not tours:
            report("sherpa produced nothing:\n%s" % out.stderr[-400:])
        return tours


PLUGIN = Diarise
