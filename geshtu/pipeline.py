"""Running the stages, then the sinks.

Deliberately dumb: it resolves names to plugins, runs them in the configured
order, and saves the session after each one. All the intelligence lives in the
stages, which is what lets a user reorder them in a config file.
"""
from __future__ import annotations

import threading
import traceback
import typing

from geshtu import plugins

if typing.TYPE_CHECKING:
    from geshtu.config import Config
    from geshtu.models import Session


class Abandon(BaseException):
    """The user asked the daemon to drop the run in progress (daemon `abandon`).

    ⚠️ A BaseException, NOT AN Exception. Stages catch Exception around their
    own network calls and carry on; an abort caught there would be swallowed and
    the run would go on, which is the one thing the button promises it will not.
    """


def process(session: "Session", cfg: "Config", report=print,
            stages: "list[str] | None" = None,
            annule: "threading.Event | None" = None) -> bool:
    """Run every configured stage (or only `stages`), then every sink.
    Returns False on failure.

    ⚠️ THE SESSION IS SAVED AFTER EACH STAGE. A crash in summarisation must
    never cost the transcription that preceded it: audio is the only thing in
    here that cannot be recomputed, and transcription is the only thing that
    takes real time.

    ⚠️ `annule` IS CHECKED AT EVERY PROGRESS LINE, not only between stages. A
    stage reports each slice it transcribes and each screen it reads, so the
    report it is handed raises Abandon as soon as the flag is up: the run stops
    at the next slice, not after the stage. A call already sent to a model is
    not interrupted; the run stops when it returns (the daemon frees the
    window at once, see daemon.abandon). The flag is checked once more before
    the sinks, which report nothing before writing. On abort the sinks do NOT
    run -- they are what clears the session folder -- so the WAVs stay and
    `reprocess` can take the run up again.

    ⚠️ ONCE THE SINKS HAVE STARTED, THEY FINISH. They get the plain report,
    not the one that raises: an abort landing during `mp3` -- after it had
    deleted the WAVs -- used to stop the run before `markdown`, and the log
    then said « the audio is kept », which was no longer true.
    """
    dit = report

    def verifie() -> None:
        if annule is not None and annule.is_set():
            raise Abandon()

    if annule is not None:
        def report(line: str) -> None:          # noqa: F811
            verifie()
            dit(line)
    try:
        return _process(session, cfg, report, stages, verifie, livre=dit)
    except Abandon:
        session.save()
        dit("abandoned -- nothing written; the audio is kept, reprocess to start again")
        return False


def _process(session, cfg, report, stages, verifie=lambda: None, livre=None) -> bool:
    available = plugins.stages()
    for name in (cfg.stages if stages is None else stages):
        stage = available.get(name)
        if stage is None:
            report("stage %r is not installed -- skipped" % name)
            continue
        report("stage: %s" % name)
        try:
            stage().run(session, cfg, report)
        except Exception:                                # noqa: BLE001
            report("stage %s failed:\n%s" % (name, traceback.format_exc()))
            session.save()
            return False
        session.save()

    verifie()                       # the last point where an abort is taken
    deliver(session, cfg, livre or report)
    return True


def deliver(session: "Session", cfg: "Config", report=print) -> None:
    """The sinks alone -- also used to rewrite the note after the speakers
    were given names (daemon `noms`)."""
    outputs = plugins.sinks()
    for name in cfg.sinks:
        sink = outputs.get(name)
        if sink is None:
            report("sink %r is not installed -- skipped" % name)
            continue
        try:
            sink().deliver(session, cfg, report)
        except Exception:                                # noqa: BLE001
            # ⚠️ A sink failure is NOT a pipeline failure. The transcript and
            # the summary already exist; a Matrix outage must not make the run
            # look lost.
            report("sink %s failed: %s" % (name, traceback.format_exc(limit=1)))
    session.save()
