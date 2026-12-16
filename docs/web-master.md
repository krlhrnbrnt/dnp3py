# Web master

A browser GUI for dnp3py's master, made for exploratory testing of one
outstation: connect over TCP or UDP, run scans and manual reads, send controls,
and watch every frame on the wire.

The page has **no login**. Anyone who can reach its port can connect to the
outstation and operate its outputs. Run it only on a network you trust.

## Run it

With Docker, from the repository root:

```bash
docker build -f docker/web/Dockerfile -t dnp3py-web .
docker run --rm -p 8080:8080 -v dnp3-web-data:/data dnp3py-web
```

Without Docker:

```bash
pip install 'dnp3py[web]'
python -m dnp3.web --port 8080
```

Then open http://localhost:8080.

| Option | Default | Meaning |
|---|---|---|
| `--host` | `0.0.0.0` | Address the page listens on. |
| `--port` | `8080` | Port the page listens on. |
| `--data-dir` | `$DNP3_WEB_DATA`, else `./dnp3-web-data` | Folder for `settings.json`. The image sets `/data`. |
| `--max-frames` | `50000` | Frames and events kept in the log; the oldest are dropped. |

### Try it against a simulated outstation

`docker/web/compose.yaml` runs the page next to dnp3py's MESA outstation
simulator on one Docker network:

```bash
docker compose -f docker/web/compose.yaml up --build
```

Open http://localhost:8080, set the outstation to `outstation`, port `20000`,
master address 1 and outstation address 10, and press Connect.

### Reaching your outstation

- **Outstation in another container.** Put both containers on one Docker
  network and use the outstation's container or service name as the host.
- **Outstation on your LAN.** Use its IP address. A container reaches the LAN
  through Docker's default network; nothing extra is needed for TCP.
- **UDP with unsolicited responses.** Many outstations send unsolicited
  responses to a fixed master port rather than back to the port a request came
  from. Set "Local UDP port" to that port and publish it as UDP
  (`-p 20000:20000/udp`), or run the container with `--network host` on Linux.

## Using the page

**Top bar.** Choose TCP or UDP, the outstation's host and port, and the master
and outstation link addresses. "On connect" chooses the startup steps the
master runs after connecting: disable unsolicited reporting, sync time, an
integrity poll, and enable unsolicited reporting. The badges next to the
buttons are the internal indication (IIN) bits of the latest response. Bits
that say a request was refused or the device is unwell are shown in red.

The page never connects by itself. If the link drops, it goes offline, shows
why, and waits for Connect. Reads and controls that were waiting when the link
dropped fail instead of being sent after the next connect.

**Reads and actions.** Integrity poll, class 1, 2 or 3 polls, a read of one
group and variation over an index range, enable or disable unsolicited
reporting, time sync, and clear restart. The master does not answer IIN bits
on its own: when the outstation reports a restart or asks for time, the badge
shows it and you choose what to send.

**Scans.** Each row polls on its own interval while connected. A new
connection starts every scan's timer from zero, so scans missed while offline
are skipped. Changes apply at once and are saved with the connection settings.

**Points.** One tab per point type, filled from whatever the outstation
reports. A row flashes when its value or flags change. Clicking a row selects
the frame that last carried it. Clicking a binary or analog output fills in the
control form.

**Controls.** CROB operations (latch on and off, pulse on and off, trip,
close) on binary outputs, or a value on an analog output in one of the four
group 41 variations. Select-before-operate or direct operate. The result for
each point is listed with the outstation's status code.

**Frame log.** Every frame sent and received, plus link events, with time,
direction, length and a one-line summary. Received frames are ochre and sent
frames cobalt. Select a frame to see its link, transport and application layers
and its bytes. A fragment spread over several frames is decoded on the frame
that completes it. Bytes that are not a valid frame are kept and marked in red.

**Downloads.** "Download text" saves the log with decodes and hex dumps.
"Download for Wireshark" saves a capture file. Each frame is wrapped in
synthetic IPv4 and TCP or UDP headers with the real ports, so Wireshark's DNP3
dissector decodes it without "Decode As". Hosts given by name appear as
192.0.2.1 (master) and 192.0.2.2 (outstation).

## What is saved

The connection settings and the scan table are saved to `settings.json` in the
data folder. Point values and the log live in memory only; download the log to
keep it. If `settings.json` is unreadable, the page starts with defaults and
says so.
