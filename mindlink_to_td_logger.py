"""MindLink ThinkGear serial -> OSC + loss-minimizing CSV logging.
Install: py -3.15 -m pip install pyserial python-osc
Run: py -3.15 mindlink_to_td_logger.py COM3 --baud 57600
"""
import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path
import sys
import time
import serial
from pythonosc.udp_client import SimpleUDPClient

BANDS = ('delta','theta','low_alpha','high_alpha','low_beta','high_beta','low_gamma','mid_gamma')

def rows(payload):
    i = 0
    while i < len(payload):
        while i < len(payload) and payload[i] == 0x55:
            i += 1
        if i >= len(payload):
            break
        code = payload[i]
        i += 1
        if code >= 0x80:
            if i >= len(payload): break
            count = payload[i]
            i += 1
            if i + count > len(payload): break
            data = payload[i:i+count]
            i += count
        else:
            if i >= len(payload): break
            data = payload[i:i+1]
            i += 1
        yield code, data

def packets(ser):
    while True:
        if ser.read(1) != b'\xAA': continue
        if ser.read(1) != b'\xAA': continue
        length = ser.read(1)
        if not length: continue
        n = length[0]
        while n == 0xAA:
            x = ser.read(1)
            if not x: break
            n = x[0]
        if n > 169: continue
        data = ser.read(n)
        checksum = ser.read(1)
        if len(data) != n or not checksum: continue
        if ((~sum(data)) & 0xff) == checksum[0]:
            yield data

def main():
    p = argparse.ArgumentParser(description='MindLink ThinkGear -> OSC + CSV logger')
    p.add_argument('port', help='Bluetooth outgoing COM port e.g. COM3')
    p.add_argument('--baud', type=int, default=57600)
    p.add_argument('--osc-port', type=int, default=9000, help='Max OSC destination port')
    p.add_argument('--td-osc-port', type=int, default=0, help='Optional second OSC destination for TouchDesigner, e.g. 7000')
    p.add_argument('--raw-osc-hz', type=float, default=50.0, help='Raw EEG UDP throttle only; 0 disables sending raw OSC. CSV always logs all received raw values.')
    p.add_argument('--log-dir', default='recordings')
    args = p.parse_args()
    clients = [SimpleUDPClient('127.0.0.1', args.osc_port)]
    if args.td_osc_port and args.td_osc_port != args.osc_port:
        clients.append(SimpleUDPClient('127.0.0.1', args.td_osc_port))
    try:
        ser = serial.Serial(args.port, args.baud, timeout=1)
    except serial.SerialException as e:
        sys.exit(f'Cannot open {args.port}: {e}\nClose MindViewer and check COM port.')
    session = datetime.now().strftime('%Y%m%d_%H%M%S')
    folder = Path(args.log_dir) / session
    folder.mkdir(parents=True, exist_ok=True)
    raw_file = folder / 'eeg_raw.csv'
    events_file = folder / 'eeg_features.csv'
    start = time.monotonic_ns()
    last_raw_osc = 0
    seen = set()
    raw_count = 0
    feature_count = 0
    print(f'Connected {args.port} @ {args.baud}; OSC destinations: ' + ', '.join(f'127.0.0.1:{port}' for port in ([args.osc_port] + ([args.td_osc_port] if args.td_osc_port and args.td_osc_port != args.osc_port else []))), flush=True)
    print(f'Recording to: {folder.resolve()}', flush=True)
    try:
        with raw_file.open('w', newline='', encoding='utf-8') as rf, events_file.open('w', newline='', encoding='utf-8') as ef:
            raw_writer = csv.writer(rf)
            event_writer = csv.writer(ef)
            raw_writer.writerow(['timestamp_utc', 'elapsed_seconds', 'raw_sample_index', 'raw_eeg'])
            event_writer.writerow(['timestamp_utc', 'elapsed_seconds', 'field', 'value'])
            try:
                for packet in packets(ser):
                    if not seen:
                        print('Valid ThinkGear packets received!', flush=True)
                    for code, data in rows(packet):
                        values = []
                        if code == 0x02 and len(data) == 1:
                            values = [('poor_signal', data[0])]
                        elif code == 0x04 and len(data) == 1:
                            values = [('attention', data[0])]
                        elif code == 0x05 and len(data) == 1:
                            values = [('meditation', data[0])]
                        elif code == 0x83 and len(data) == 24:
                            values = [(name, int.from_bytes(data[j*3:j*3+3], 'big')) for j, name in enumerate(BANDS)]
                        elif code == 0x80 and len(data) == 2:
                            values = [('raw', int.from_bytes(data, 'big', signed=True))]
                        for name, value in values:
                            now_ns = time.monotonic_ns()
                            elapsed = (now_ns - start) / 1e9
                            utc = datetime.now(timezone.utc).isoformat(timespec='microseconds')
                            if name == 'raw':
                                raw_writer.writerow([utc, f'{elapsed:.6f}', raw_count, value])
                                raw_count += 1
                                if args.raw_osc_hz > 0 and (now_ns - last_raw_osc) / 1e9 >= 1 / args.raw_osc_hz:
                                    for client in clients:
                                        client.send_message('/eeg/raw', value)
                                    last_raw_osc = now_ns
                            else:
                                event_writer.writerow([utc, f'{elapsed:.6f}', name, value])
                                feature_count += 1
                                for client in clients:
                                    client.send_message('/eeg/' + name, value)
                            if name not in seen:
                                print('Receiving:', name, value, flush=True)
                                seen.add(name)
                            if (raw_count + feature_count) % 1000 == 0:
                                rf.flush()
                                ef.flush()
            except KeyboardInterrupt:
                print('\nStopped by user.')
            except serial.SerialException as e:
                print('Serial connection lost:', e)
    finally:
        ser.close()
        print(f'Saved {raw_count} raw samples and {feature_count} feature updates to {folder.resolve()}')

if __name__ == '__main__':
    main()
