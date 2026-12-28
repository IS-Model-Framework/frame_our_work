"""Verify real device events in a native XSpace without loading TensorFlow.

Wire fields: OpenXLA third_party/tsl/tsl/profiler/protobuf/xplane.proto.
The native archive is not modified by this reader.
"""

import re
from collections import defaultdict


def fields(data):
    pos = 0

    def varint():
        nonlocal pos
        result = 0
        for shift in range(0, 70, 7):
            if pos >= len(data):
                raise ValueError("truncated XSpace varint")
            byte = data[pos]
            pos += 1
            result |= (byte & 127) << shift
            if byte < 128:
                return result
        raise ValueError("invalid XSpace varint")

    while pos < len(data):
        tag = varint()
        key, wire = tag >> 3, tag & 7
        if key == 0:
            raise ValueError("invalid XSpace tag")
        if wire == 0:
            yield key, varint()
            continue
        length = varint() if wire == 2 else {1: 8, 5: 4}[wire]
        end = pos + length
        if end > len(data):
            raise ValueError("truncated XSpace field")
        if wire == 2:
            yield key, data[pos:end]
        pos = end


def grouped(data):
    result = defaultdict(list)
    for key, value in fields(data):
        result[key].append(value)
    return result


def name(msg, key=2):
    return bytes(msg.get(key, [b""])[0]).decode("utf-8", errors="replace")


def inspect_xspace(raw):
    devices = []
    for key, data in fields(memoryview(raw)):
        if key != 1:
            continue
        plane = grouped(data)
        match = re.fullmatch(r"/device:TPU:\d+", name(plane))
        if match is None:
            continue
        meta = {}
        for entry in plane[4]:
            pair = grouped(entry)
            meta[pair.get(1, [0])[0]] = name(grouped(pair[2][0]))
        lines = {}
        forward = []
        for data in plane[3]:
            line = grouped(data)
            label = name(line) or name(line, 11)
            for data in line[4]:
                event = grouped(data)
                duration = event.get(3, [0])[0]
                if not 0 < duration < 2**63:
                    continue
                lines[label] = lines.get(label, 0) + 1
                event_name = meta.get(event.get(1, [0])[0], "")
                if re.search(r"flex_baseline_forward|flex_attention", event_name, re.IGNORECASE):
                    forward.append(dict(line=label, name=event_name[:250], duration_ps=duration))
        devices.append(dict(plane=match[0], positive_duration_events=lines, forward=forward))
    return devices
