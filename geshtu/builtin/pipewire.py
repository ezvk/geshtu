"""Capture from PipeWire: a microphone, the system output, or ONE application.

⚠️ THE APPLICATION CASE IS THE WHOLE POINT, AND IT IS NOT OBVIOUS.

Recording the system output mixes everything that plays; a microphone picks up
the whole room. To capture one browser tab and nothing else you have to reach
the stream itself -- and there are two dead ends on the way:

  1. You CANNOT point a recorder at a stream. A capture linked only to another
     stream has no clock driver, so nothing flows: the measured result is a
     44-byte file with n_samples 0.
  2. You CANNOT move the application to a capture sink either -- it would stop
     being audible.

So: create a silent null sink, and DERIVE the stream into it by ADDING a link,
leaving the existing link to the speakers untouched.

    Firefox:output_FL --+--> Speaker:playback_FL      (untouched, still heard)
                        +--> geshtu-tap:playback_FL   (added, recorded)

⚠️ MEASURED, WITH A CONTROL -- same sink, same stream playing, only the link
differs:   link present -24.1 dB     link cut -91.0 dB (silence)

And with a deliberate second stream playing to the same default sink: the
derived 440 Hz reads -24.1 dB while the undervied 1200 Hz reads -55.3 dB --
which is exactly the bandpass filter's own leakage on a pure 440 Hz tone.
Nothing of the other stream gets in.

The control is not a formality. Three earlier arrangements produced audio
while not working at all, because a recorder whose target does not exist falls
back to the default sink IN SILENCE. Without the negative case you cannot tell
a tap from a fallback.

⚠️ THE SINK EXISTS ONLY WHILE RECORDING. Declared permanently, it shows up in
every audio chooser, where one click sends the whole machine's sound into a
void. No property hides a node from those UIs: node.disabled prevents creation,
priority.session only demotes, and neither node.hidden nor node.virtual exists.
So it is created at start and destroyed at stop.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time

from geshtu import plugins
from geshtu.models import Track

SINK = "geshtu-tap"

# A browser is one program for every tab: its streams are offered one by one
# (a meeting tab, not the video in the next one). Any other application is
# offered whole. ezvk : « soit l'appli, soit une des tabs du navigateur ».
NAVIGATEURS = ("firefox", "librewolf", "zen", "chromium", "chrome", "brave",
               "vivaldi", "opera", "epiphany", "ladybird", "qutebrowser")


def nom_appli(props: dict) -> str:
    """The program a stream belongs to. ⚠️ application.name is often absent
    from the NODE: Teams for Linux carries only node.name (2026-11-20)."""
    return props.get("application.name") or props.get("node.name") or "?"


def navigateur(props: dict) -> bool:
    return any(n in nom_appli(props).lower() for n in NAVIGATEURS)


SINK_ARGS = (
    "{ factory.name=support.null-audio-sink"
    " node.name=%s"
    ' node.description="geshtu (recording in progress)"'
    " media.class=Audio/Sink"
    " object.linger=true"
    " audio.position=[FL,FR]"
    " priority.session=0"
    " priority.driver=0 }" % SINK
)


def _run(*cmd) -> str:
    return subprocess.run(cmd, capture_output=True, text=True).stdout


def _dump() -> list:
    try:
        return json.loads(_run("pw-dump"))
    except ValueError:
        return []


class PipeWireSource:
    name = "pipewire"

    # -- discovery ------------------------------------------------------
    def targets(self) -> list[plugins.Target]:
        """The audio STREAMS, plus two defaults. Not the device list.

        ezvk, seeing the first version: "tu listes tous les outputs et les
        micros, il faut juste les flux audio". He was right -- eleven sinks,
        five of them AirPlay speakers in other rooms, to pick one browser tab.
        Enumerating hardware is not choosing what to record.

        So: one entry per playing stream, and exactly two fallbacks -- your
        microphone and whatever the machine is playing through. A specific
        device can still be addressed by its node name on the command line;
        it just does not belong in a list you read while a meeting starts.

        ⚠️ SEVERAL INSTANCES OF THE SAME PROGRAM SHARE A node.name, and
        several streams of one program do too. Measured: four Firefox streams
        on one pid, two separate Moonlight windows. So a stream is addressed
        by node id, and derivation links PORT IDS -- `Firefox:output_FL`
        cannot say which Firefox, or which tab.

        ⚠️ AND ONLY NODES THAT OWN AN OUTPUT PORT. Four nodes were named
        "Moonlight" and two carried no port at all: picking one of those links
        nothing, and the recording is an hour of the capture sink's silence.
        """
        out: list[plugins.Target] = []

        nodes = _nodes()
        with_ports = _nodes_with_ports()
        counts: dict[str, int] = {}
        for props in nodes.values():
            label = (props.get("media.name") or "").strip()
            counts[label] = counts.get(label, 0) + 1
        for nid, props in sorted(nodes.items()):
            # One line per stream for the browsers only (one per tab).
            if nid not in with_ports or not navigateur(props):
                continue
            app = nom_appli(props)
            media = (props.get("media.name") or "").strip()
            # two untitled streams of one program are otherwise
            # indistinguishable; the node id is the only handle there is
            if not media or counts.get(media, 0) > 1:
                media = ("%s #%d" % (media, nid)).strip()
            mark = "▶ " if props.get("_state") == "running" else "‖ "
            out.append(plugins.Target("node:%d" % nid, app, "app",
                                      (mark + media)[:72]))

        # ⚠️ ONE ENTRY PER APPLICATION, ALL ITS STREAMS. A call is not one
        # stream: Teams for Linux held four output streams in one meeting
        # (2026-11-20), and the sound of a shared window arrived on one opened
        # mid-call. Picking a single node loses the voices or the share; the
        # whole output takes the rest of the machine with it (ezvk : « source
        # réunion teams qui prend tous les flux de teams uniquement »).
        apps: dict[str, list] = {}
        for nid, props in nodes.items():
            if nid in with_ports and not navigateur(props):
                apps.setdefault(nom_appli(props), []).append(props.get("_state") == "running")
        for app, etats in sorted(apps.items()):
            mark = "▶ " if any(etats) else "‖ "
            out.append(plugins.Target("appli:" + app, app, "app",
                                      "%sall its streams (%d now)" % (mark, len(etats))))

        # ⚠️ Playing streams first: the list is read in a hurry, at the moment
        # a meeting starts, and the one that matters is almost always the one
        # making sound.
        out.sort(key=lambda t: (t.kind != "app", not t.detail.startswith("▶")))

        # ⚠️ THE DEFAULTS ARE RESOLVED WHEN RECORDING STARTS, NOT HERE. What
        # the machine plays through changes between reading a list and
        # pressing record -- plugging in a headset is enough. Resolving at
        # listing time once cost 22 minutes of a meeting captured from a
        # speaker nobody was using.
        mic, sink = _defaults()
        out.append(plugins.Target("default:mic", "My microphone", "mic",
                                  mic or "(none found)"))
        out.append(plugins.Target("default:output", "Everything I hear",
                                  "output", sink or "(none found)"))
        return out

    # -- the tap --------------------------------------------------------
    def _sink_present(self) -> bool:
        return any(x.strip().startswith(SINK + ":")
                   for x in _run("pw-link", "-i").splitlines())

    def _create_sink(self) -> bool:
        """⚠️ WAIT FOR THE PORTS, do not trust pw-cli's exit code. Creation is
        asynchronous; a recorder started too early does not find its target and
        falls back to the default sink in silence."""
        if self._sink_present():
            return True
        subprocess.run(["pw-cli", "create-node", "adapter", SINK_ARGS],
                       capture_output=True)
        for _ in range(30):
            if self._sink_present():
                return True
            time.sleep(0.1)
        return False

    def _destroy_sink(self) -> None:
        for obj in _dump():
            props = ((obj.get("info") or {}).get("props") or {})
            if props.get("node.name") == SINK:
                subprocess.run(["pw-cli", "destroy", str(obj["id"])],
                               capture_output=True)

    def _derive(self, node_id: int, session) -> int:
        """Add links from ONE node's output ports to the tap. Non-destructive.

        ⚠️ BY PORT ID, NOT BY PORT NAME. Port names carry the node NAME, which
        several instances of the same program share -- linking by name would
        tap every one of them. Ids address exactly one.

        A link that already exists makes pw-link fail; that is expected,
        because the watcher below reruns this every two seconds.
        """
        tap = {p["name"]: p["id"] for p in _ports_of_name(SINK, "in")}
        made = []
        for port in _ports_of_node(node_id, "out"):
            channel = port["name"].rsplit("_", 1)[-1]
            dst = tap.get("playback_" + (channel if channel in ("FL", "FR") else "FL"))
            if dst is None:
                continue
            if subprocess.run(["pw-link", str(port["id"]), str(dst)],
                              capture_output=True).returncode == 0:
                made.append("%d\t%d" % (port["id"], dst))
        if made:
            with (session.root / "links.tsv").open("a") as fh:
                fh.write("\n".join(made) + "\n")
        return len(made)

    def _cut_links(self, session) -> None:
        """Remove only the links WE made -- hence the journal. Cutting by
        pattern would also drop links the user or the session manager made."""
        journal = session.root / "links.tsv"
        try:
            lines = journal.read_text().splitlines()
        except OSError:
            return
        for line in dict.fromkeys(lines):
            parts = line.split("\t")
            if len(parts) == 2:
                subprocess.run(["pw-link", "-d"] + parts, capture_output=True)
        journal.unlink(missing_ok=True)

    # -- recording ------------------------------------------------------
    def start(self, session, target: plugins.Target, index: int) -> Track:
        rate, channels = 16000, 1
        wav = session.root / ("%s-%s-%03d.wav" % (target.kind, _safe(target.key), index))
        cmd = ["pw-record", "--rate", str(rate), "--channels", str(channels)]

        # ⚠️ RESOLVED NOW, and named in the returned Track so a wrong source
        # is visible at the start rather than an hour later.
        if target.key == "default:mic":
            mic, _ = _defaults()
            if not mic:
                raise RuntimeError("no default microphone")
            target = plugins.Target(mic, mic, "mic")
        elif target.key == "default:output":
            _, sink = _defaults()
            if not sink:
                raise RuntimeError("no default output")
            target = plugins.Target(sink, sink, "output")

        node_id = None
        appli = target.key.split(":", 1)[1] if target.key.startswith("appli:") else None
        if appli is not None:
            if not self._create_sink():
                raise RuntimeError("could not create the capture sink %s" % SINK)
            cmd += ["--target", SINK, "-P", "stream.capture.sink=true"]
        elif target.kind == "app":
            node_id = int(target.key.split(":", 1)[1])
            if node_id not in _nodes():
                raise RuntimeError("that stream is gone -- list the targets again")
            if not self._create_sink():
                raise RuntimeError("could not create the capture sink %s" % SINK)
            cmd += ["--target", SINK, "-P", "stream.capture.sink=true"]
        elif target.kind == "output":
            # ⚠️ stream.capture.sink is tied to the MODE, never to a setting:
            # on a microphone it diverts the capture to the default output.
            cmd += ["--target", target.key, "-P", "stream.capture.sink=true"]
        else:
            cmd += ["--target", target.key]

        cmd.append(str(wav))
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        (session.root / ("%s.pid" % _safe(target.key))).write_text(str(proc.pid))

        if appli is not None:
            with_ports = _nodes_with_ports()
            liens = sum(self._derive(nid, session) for nid, p in _nodes().items()
                        if nom_appli(p) == appli and nid in with_ports)
            # Same rule as one stream: zero links is a hard failure.
            if liens == 0:
                raise RuntimeError("%s plays nothing right now -- nothing was linked" % appli)
            self._watch(None, {}, session, appli=appli)
        elif target.kind == "app":
            props = _nodes().get(node_id, {})
            # ⚠️ ZERO LINKS IS A HARD FAILURE, NEVER A WARNING. Without a
            # link the recorder happily captures the capture sink's own
            # silence for as long as you let it, and every level readout
            # along the way looks healthy. Refuse now.
            if self._derive(node_id, session) == 0:
                raise RuntimeError(
                    "could not derive that stream -- nothing was linked")
            self._watch(node_id, props, session)

        return Track(kind=target.kind, source=target.label, segments=[wav])

    def _watch(self, node_id, props: dict, session, appli: str | None = None) -> None:
        """Re-derive every two seconds.

        ⚠️ WHY A LOOP AND NOT A SINGLE LINK. A reloaded tab, a restarted call
        or an advert slotted in opens a NEW node; the original link dies with
        the old one and from then on you record silence, while everything
        still looks healthy.

        ⚠️ AND IT FOLLOWS THE NODE, NOT THE PROCESS. Following the process id
        is the obvious way to survive a reload -- and it is wrong here.
        Measured: four Firefox streams, four different tabs, ALL on pid 40428.
        Following that pid would quietly fold every other tab into the
        recording, which is the exact leakage this source exists to prevent.

        So: the node while it lives, and if it dies, one attempt to re-acquire
        by (process, stream title) -- which catches a reload without catching
        its neighbours.

        ⚠️ ONLY WHEN THAT TITLE NAMES ONE STREAM: never « AudioStream » nor an
        empty one, never among two candidates. A reloaded tab with a generic
        title is no longer followed -- silence rather than the next tab.

        ⚠️ AND THAT SILENCE IS SAID, never implicit: the watcher writes each
        loss and each recovery to perdu.log in the session folder, read by
        suivi() for the daemon's status and its stop report.
        """
        spec = {
            "node": node_id,
            "pid": props.get("application.process.id"),
            "media": props.get("media.name"),
            # Whole application: EVERY output stream it has, re-read each
            # round -- a stream opened mid-call is derived within two seconds.
            "appli": appli,
        }
        script = session.root / "watch.py"
        script.write_text(WATCHER)
        proc = subprocess.Popen(
            [sys.executable, str(script), str(session.root), json.dumps(spec)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        (session.root / "watch.pid").write_text(str(proc.pid))

    def stop(self, session) -> None:
        pids = []
        # ⚠️ ONLY REAL PIDS. kill(0) signals the daemon's own group, kill(-1)
        # every process of the user; waitpid(0) reaps any child of ours.
        for f in sorted(session.root.glob("*.pid")):
            try:
                pid = int(f.read_text().strip())
                if pid > 0:
                    pids.append(pid)
            except (OSError, ValueError):
                pass
            f.unlink(missing_ok=True)
        for pid in pids:
            try:
                os.kill(pid, signal.SIGINT)
            except OSError:
                pass
        # ⚠️ WAIT for the writers to exit. A WAV read before its RIFF header is
        # finalised makes the ASR return an intermittent HTTP 400.
        deadline = time.time() + 5
        while time.time() < deadline and any(_alive(p) for p in pids):
            time.sleep(0.1)
        for pid in pids:
            if _alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        self._cut_links(session)
        self._destroy_sink()


def _nodes() -> dict[int, dict]:
    """Every application stream, by node id, with its node STATE folded in.

    ⚠️ THE STATE IS WHAT THE TITLE OFTEN IS NOT: available. ezvk: "on n'a pas
    tous les titres de fenetre ffox, parfois seulement audiostream". Measured:
    some Firefox streams really do carry media.name = "AudioStream" and
    nothing else -- no window title, no tab id, nothing in the whole property
    set. The browser only names a stream when it comes from a media element
    whose title it knows.

    But `running` versus `idle` is always there, and it answers the question
    one is actually asking while picking a source: which of these is making
    sound right now. So it is carried alongside and shown.
    """
    found = {}
    for obj in _dump():
        info = obj.get("info") or {}
        props = dict(info.get("props") or {})
        if props.get("media.class") != "Stream/Output/Audio":
            continue
        name = props.get("node.name") or ""
        # our own tools: listing them would invite recording ourselves
        if not name or name.startswith(("pw-record", "pw-play", "pw-cat", "geshtu")):
            continue
        props["_state"] = info.get("state") or "unknown"
        found[obj["id"]] = props
    return found


def _defaults() -> tuple[str, str]:
    """The node names of the default source and sink, right now.

    Read from the metadata the session manager actually uses, not guessed
    from a device list: a machine has several plausible microphones and
    exactly one that is selected.
    """
    mic = sink = ""
    for obj in _dump():
        if obj.get("type", "").endswith("Metadata"):
            for entry in obj.get("metadata") or []:
                key, value = entry.get("key"), entry.get("value")
                name = value.get("name") if isinstance(value, dict) else value
                if key == "default.audio.source":
                    mic = name or mic
                elif key == "default.audio.sink":
                    sink = name or sink
    return mic, sink


def _nodes_with_ports() -> set[int]:
    """Node ids that own at least one output port -- i.e. that can be tapped."""
    found = set()
    for obj in _dump():
        if not obj.get("type", "").endswith("Port"):
            continue
        props = (obj.get("info") or {}).get("props") or {}
        if props.get("port.direction") == "out" and props.get("node.id") is not None:
            found.add(props["node.id"])
    return found


def _ports_of_node(node_id: int, direction: str) -> list[dict]:
    out = []
    for obj in _dump():
        if not obj.get("type", "").endswith("Port"):
            continue
        props = (obj.get("info") or {}).get("props") or {}
        if props.get("node.id") == node_id and props.get("port.direction") == direction:
            out.append({"id": obj["id"], "name": props.get("port.name") or ""})
    return out


def _ports_of_name(node_name: str, direction: str) -> list[dict]:
    ids = [o["id"] for o in _dump()
           if (((o.get("info") or {}).get("props") or {}).get("node.name") == node_name)]
    out = []
    for nid in ids:
        out.extend(_ports_of_node(nid, direction))
    return out


WATCHER = """import json
import pathlib
import subprocess
import sys
import time

root = pathlib.Path(sys.argv[1])
spec = json.loads(sys.argv[2])
SINK = "%s"


def nom_appli(props):
    return props.get("application.name") or props.get("node.name") or "?"


def dump():
    try:
        return json.loads(subprocess.run(["pw-dump"], capture_output=True,
                                         text=True).stdout)
    except ValueError:
        return []


# Titles a browser gives a stream it knows nothing about: every tab can carry
# them, so they name no tab.
GENERIQUES = ("", "AudioStream")


def resolve(objs, props_of):
    \"\"\"The node to derive right now: the one chosen, or its replacement
    after a reload -- same process AND same title, never the process alone.

    AND ONLY A TITLE THAT NAMES ONE STREAM. Every tab of a browser shares
    its pid, and many of its streams are called "AudioStream". Re-acquiring
    on such a title, or among several candidates, picked the first live
    neighbour: a reload of the meeting tab went on recording the video in the
    next one, in silence. Silence is recorded rather than a neighbour.\"\"\"
    live = set()
    for oid, p in props_of.items():
        if p.get("media.class") == "Stream/Output/Audio":
            live.add(oid)
    if spec.get("appli"):
        return [oid for oid in sorted(live) if nom_appli(props_of[oid]) == spec["appli"]]
    if spec["node"] in live:
        return [spec["node"]]
    if (spec.get("media") or "").strip() in GENERIQUES:
        return []
    cands = [oid for oid in sorted(live)
             if (spec.get("pid") is None
                 or props_of[oid].get("application.process.id") == spec["pid"])
             and props_of[oid].get("media.name") == spec["media"]]
    if len(cands) == 1:
        spec["node"] = cands[0]
        return cands
    return []


def note(quoi):
    with (root / "perdu.log").open("a") as fh:
        fh.write("{:.0f} {} {}\\n".format(time.time(), quoi, spec.get("node")))


perdu = False
while (root / "watch.pid").exists():
    objs = dump()
    props_of = {o.get("id"): ((o.get("info") or {}).get("props") or {}) for o in objs}
    nodes = resolve(objs, props_of)
    # One stream followed: its loss is written down, and so is its recovery.
    # A whole application playing nothing for a while is not a loss.
    if not spec.get("appli") and bool(nodes) == perdu:
        perdu = not nodes
        note("perdu" if perdu else "repris")
    if nodes:
        tap = {}
        for o in objs:
            if not o.get("type", "").endswith("Port"):
                continue
            p = (o.get("info") or {}).get("props") or {}
            holder = props_of.get(p.get("node.id"), {})
            if holder.get("node.name") == SINK and p.get("port.direction") == "in":
                tap[p.get("port.name")] = o["id"]
        for o in objs:
            if not o.get("type", "").endswith("Port"):
                continue
            p = (o.get("info") or {}).get("props") or {}
            if p.get("node.id") not in nodes or p.get("port.direction") != "out":
                continue
            chan = (p.get("port.name") or "").rsplit("_", 1)[-1]
            dst = tap.get("playback_" + (chan if chan in ("FL", "FR") else "FL"))
            if dst is None:
                continue
            r = subprocess.run(["pw-link", str(o["id"]), str(dst)],
                               capture_output=True)
            if r.returncode == 0:
                with (root / "links.tsv").open("a") as fh:
                    fh.write("%%d\\t%%d\\n" %% (o["id"], dst))
    time.sleep(2)
""" % SINK


def suivi(root) -> dict:
    """What the watcher wrote about the stream it follows: {"perdu": lost
    right now, "pertes": how many times}. Nothing written, nothing lost."""
    try:
        lignes = (root / "perdu.log").read_text().split("\n")
    except OSError:
        return {"perdu": False, "pertes": 0}
    etats = [ligne.split()[1] for ligne in lignes if len(ligne.split()) >= 2]
    return {"perdu": bool(etats) and etats[-1] == "perdu",
            "pertes": etats.count("perdu")}


def _alive(pid: int) -> bool:
    """⚠️ A CHILD THAT EXITED IS A ZOMBIE UNTIL SOMEONE WAITS FOR IT, and
    kill(pid, 0) succeeds on a zombie. pw-record and the watcher are this
    daemon's children, never waited for: stop() saw them « alive » for its
    whole five seconds after they had exited, unless another thread happened
    to start a subprocess (which reaps them) meanwhile. Reaped here first; a
    recorder left by a previous daemon is not our child and is only probed."""
    if pid <= 0:                                    # a group, not a process
        return False
    try:
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text)[:32].strip("-") or "track"


PLUGIN = PipeWireSource
