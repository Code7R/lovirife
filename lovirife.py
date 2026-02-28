#!/usr/bin/python3
#
# Little wrapper for ffmpeg and rife-ncnn-vulkan utility for high-fps
# interpolation of larger videos.
#
# Copyright (c) 2025-2026, Eduard Bloch
# License: MIT
#

import argparse
import datetime
import os
import queue
import shlex
import subprocess
import json
import sys
import threading
import time
from os.path import join as opj

#import tracemalloc

from PIL import Image, ImageDraw, ImageFont
from rife_ncnn_vulkan_python import Rife

ffmpeg = ["ffmpeg", "-y", "-loglevel", "warning"]
fac = 2
red_fac = -1
launcher = []

#tracemalloc.start()

t_start = time.time()

parser = argparse.ArgumentParser(description=f'Slicing video frame interpolation with FFmpeg and RIFE encoding library.', formatter_class=argparse.ArgumentDefaultsHelpFormatter)
parser.add_argument("-i", "--input", type=str, help=f"Input file", metavar="PATH", required=True)
parser.add_argument("-o", "--output", type=str, metavar="PATH", help=f"Output file; if none: auto-select somewhere alongside of input with a modified filename")
parser.add_argument("-t", "--temp-dir", type=str, metavar="PATH", help=argparse.SUPPRESS, required=False)
parser.add_argument("-T", "--staging-dir", type=str, metavar="PATH", help=f"Location to store temporary files")
#parser.add_argument("--keep-staging", action=argparse.BooleanOptionalAction, default=False, help=f"Choose to not erase intermediate compressed chunks")
parser.add_argument("-r", "--resume", action=argparse.BooleanOptionalAction, default=False, help=f"Skip some expensive tool calls if the output file already exists. DANGEROUS! Changed parameters might be overlooked!")
parser.add_argument("-j", "--thread-opt", default=4, help=f"Thread count hint for interpolation")
parser.add_argument("-S", "--slice-len", type=int, default=60, metavar='SECS', help=f"Slice length in seconds")
parser.add_argument("-b", "--begin", type=int, default=0, metavar='STARTSEC', help=f"Position where to begin the processing")
parser.add_argument("-e", "--end", type=int, default=0, metavar='ENDSEC', help=f"Position to stop processing")
parser.add_argument("-m", "--rife-model", default="rife-v4.6", metavar='NN', help=f"RIFE NN model")
parser.add_argument("-a", "--abr", default="112k", type=str, metavar="BITRATE", help="Output bitrate for stereo audio streams, -1 for defaults")
parser.add_argument("-A", "--sabr", default="160k", type=str, metavar="BITRATE", help="Output bitrate for surround audio streams, -1 for defaults")
#parser.add_argument("--args-video", type=str, default="", help="Custom arguments to the output encoding command; follows shell rules and leading - should be quoted")
parser.add_argument("-Q", "--video-quality", default=-1, type=str, metavar="BITRATE", help="Reduction factor determining video quality or -1 to auto-select based on frame size")
parser.add_argument("--ocodec", default="libx264", type=str, help="Output video codec implementation, see ffmpeg manual")
parser.add_argument("--acodec", default="libopus", type=str, help="Output audio codec implementation, see ffmpeg manual")
parser.add_argument("-d", "--debug", action=argparse.BooleanOptionalAction, default=False, help=f"Display additional information for debugging")
parser.add_argument("-l", "--launch-cmd", type=str, default="nice -n18", help=f"Launcher command which wraps the calls while modifying their system behavior, like reducing process priority")
# XXX: how to handle multiple generated images in the API?
parser.add_argument("-N", "--fps-factor", type=int, default=fac, help=f"Factor to FPS in the result video")
parser.add_argument("--ibs", type=int, default=30, help=f"Input buffer size (queue length, number of frames)")
parser.add_argument("--obs", type=int, default=50, help=f"Output buffer size (queue length, number of frames)")
parser.add_argument("--control-picture", type=int, default=300, metavar="FRAMES", help=f"Render a test picture in the staging directory, with the intervals specified as frames, 0 to disable")
parser.add_argument("--gpuid", type=int, default=0, help=f"GPU id to use, -1 for CPU")
parser.add_argument("--map-subs", action=argparse.BooleanOptionalAction, default=True, help=f"Include subtitles from original input")
parser.add_argument("--map-meta", action=argparse.BooleanOptionalAction, default=True, help=f"Include chapter navigation information and other metadata from original input")
args = parser.parse_args()

iname_stem, iname_ext = os.path.splitext(os.path.basename(args.input))

if not args.output:
    args.output = opj(os.path.dirname(args.input), f"{iname_stem}.INTERPOLATED{iname_ext}")

oname_stem, oname_ext = os.path.splitext(args.output)

if not args.staging_dir:
    args.staging_dir = oname_stem + ".staging"

args.staging_dir = os.path.normpath(args.staging_dir)
fac = args.fps_factor

if fac < 1 or fac > 2:
    exit("ERROR: only factor 1 or 2 supported for now")

if args.launch_cmd:
    launcher = shlex.split(args.launch_cmd)


def dbg_log(msg):
    with open(opj(args.staging_dir, "debug.log"), "at") as fh:
        print("# " + str(msg), file=fh)
        print(shlex.join(msg), file=fh)


def dbg_run(cmd):
    msg = "D: " + shlex.join(cmd)
    if args.debug:
        print(msg)
    dbg_log(cmd)
    subprocess.run(cmd, check=True)


def in_sdir(x: str):
    return opj(args.staging_dir, x.rstrip())


os.makedirs(args.staging_dir, exist_ok=True)

ochunk_list_path = in_sdir("list.txt")
ichunk_list_path = in_sdir("ichunk_list.txt")

print(f"Encoding {args.input} to {args.output}; staging dir: {args.staging_dir}/, temp dir: {args.temp_dir}/")

probeCmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", "-print_format", "json", args.input]
dbg_log(probeCmd)
probeResult = subprocess.run(probeCmd, stdout=subprocess.PIPE, text=True)
with open(opj(args.staging_dir, "ffprobe.json"), "wt") as fh:
    print(probeResult.stdout, file=fh)
probed = json.loads(probeResult.stdout)

print("Inspecting input streams...")
fps_orig = fps_high = 0.0
audio_map_and_enc = []
width = height = 1

stream_infos = probed.get('streams', None)
input_infos = probed.get('format', None)
if not stream_infos or not input_infos:
    exit(f"ERROR: Failed to extract stream information from {args.input}")

a_index=-1
has_subs = False
has_pic_subs = False

for l in stream_infos:
    ct = l.get('codec_type', '')
    if args.map_subs and ct == "subtitle":
        has_subs = True
        cn = l.get('codec_name', '')
        # FIXME: detect image-style subs explicitly and work around them below, otherwise video stream gets damaged
        if "pgs_sub" in cn or "dvd_sub" in cn:
            has_pic_subs = True
    if ct == 'audio':
        a_index += 1
        audio_map_and_enc += [f"-c:a:{a_index}", args.acodec, "-map", f"1:a:{a_index}"]
        if args.acodec != "copy":
            if l.get("channels", 2) > 2 and args.sabr != "-1":
                audio_map_and_enc += [f"-b:a:{a_index}", args.sabr]
                cl = l.get("channel_layout", "")
                if "opus" in args.acodec and "side" in cl:
                    print(f"Set ordinary 5.1 layout as workround for Opus because unsupported layout found ({cl}) in audio stream {a_index}")
                    audio_map_and_enc += [f"-ac:a:{a_index}", "6"]
            if l.get("channels", 2) < 3 and args.abr != "-1":
                audio_map_and_enc += [f"-b:a:{a_index}", args.abr]
    if ct == 'video':
        if "r_frame_rate" in l:
            fps_orig = l["r_frame_rate"]
            if isinstance(fps_orig, str) and "/" in fps_orig:
                num, den = fps_orig.strip().split("/")
                fps_orig = float(num) / float(den)
                fps_high = f"{float(num)*fac} / {float(den)}"
            else:
                fps_orig = float(fps_orig)
                fps_high = fps_orig * fac
        if "height" in l:
            height = int(l["height"])
            if args.video_quality == -1:
                # not exactly real science, just give low-res videos at least a little quality boost by lowering RF, like choosing 15 for sub-720p
                xmod = (height-480)/105
                red_fac = 15 + int(max(min(xmod, 5), 0))
        if "width" in l:
            width = int(l["width"])

if args.video_quality != -1:
    red_fac = int(args.video_quality)
elif red_fac == -1:
    red_fac = 20

# size of the frame in RGB representation
frame_size = width * height * 3

assert fps_high, "Unable to calculate interpolated FPS value"
# base command to convert input data
ex_cmd = launcher + ffmpeg + ["-i", args.input, "-fps_mode", "passthrough"]
irange = []
if args.begin:
    irange = ["-ss", str(datetime.timedelta(seconds=float(args.begin)))]
if args.end:
    irange += ["-to", str(datetime.timedelta(seconds=float(args.end)))]
ex_cmd += irange

f_duration = float(args.end if args.end else input_infos.get("duration", 1)) - float(args.begin if args.begin else 0)
duration = str(datetime.timedelta(seconds=f_duration))

dec_cmd = [*ex_cmd, "-f", "image2pipe", "-pix_fmt", "rgb24", "-vcodec", "rawvideo", "-map", "0:v:0", "-an", "-sn", "-dn", "-"]
dbg_log(dec_cmd)

map_meta = ["-map_chapters", "1", "-map_metadata", "1"] if args.map_meta else []

map_subs = []
subs_input_args = []

if has_subs:
    # FIXME: trying to work around apparent corruption of video stream when an image-based sub appears in encoding
    if not has_pic_subs:
        map_subs = ["-map", "1:s?", "-c:s", "copy"] if args.map_subs else []
    else:
        # FIXME: this part is not working well; video stream is not damaged but the sub timing is not right
        #subs_input_args = ['-i', opj(args.staging_dir, 'subs.mkv')]
        #dbg_run([*launcher, *ffmpeg, "-i", args.input, '-map', '0:s', '-c:s', 'copy', subs_input_args[-1]])
        #map_subs = ["-map", "2:s", "-c:s", "copy"]
        # FIXME: use mkvmerge instead (below) to get the subs embedded with correct timing
        print("\nWARNING: Image based subtitles found. They are ignored for now. Will create a second version with subs for review.\n", file=sys.stderr)

enc_cmd = [*launcher, *ffmpeg,
           "-framerate", str(fps_high),
           "-t", duration,
           "-f", "rawvideo",
           "-pixel_format", "rgb24",
           "-s", f"{width}x{height}",
           "-i", "-",
           *irange,
           "-i", args.input,
           *subs_input_args,
           "-map", "0:v",
           *audio_map_and_enc,
           "-c:v", args.ocodec,
           *map_subs,
           *map_meta,
           "-pix_fmt", "yuv420p",
           "-crf", f"{int(red_fac)}",
           args.output]
dbg_log(enc_cmd)

q_from = queue.Queue(args.ibs)
q_to = queue.Queue(args.obs)


def decoder(cmd):
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    while True:
        frame = bytearray()
        while True:
            more = p.stdout.read(frame_size - len(frame))
            if not more:
                q_from.put(None)  # exit hint
                return
            frame.extend(more)
            if len(frame) >= frame_size:
                break
        q_from.put(frame)


def encoder(cmd):
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    while True:
        xx = q_to.get()
        if xx is None:
            p.stdin.close()
            p.wait()
            assert 0 == p.poll()
            break
        # XXX: maybe useless if that is a blocking write
        while xx:
            written = p.stdin.write(xx)
            xx = xx[written:]
        del xx
        # abort soon if the encode processor has terminated anyway
        if p.poll() is not None:
            exit(p.poll())

t1 = threading.Thread(target=decoder, args=[dec_cmd])
t2 = threading.Thread(target=encoder, args=[enc_cmd])
t1.start()
t2.start()

cp_font = None

def render_cp(img, frame_id: int):
    global cp_font, cp_path
    fs=int(img.height/21)
    if not cp_font:
        cp_font = ImageFont.load_default(size=fs)
        if cp_font.getlength("888:88:88.020000") >= (img.width + fs):
            # ick, overflow possible?
            return
        cp_path = opj(args.staging_dir, "cp.jpg")
    draw = ImageDraw.Draw(img)
    t_position = (frame_id / fps_orig)
    msg = str(datetime.timedelta(seconds=t_position))
    draw.text((fs, fs), msg, fill="yellow", font=cp_font)
    img.save(cp_path)
    t_remain = f_duration - t_position
    s_remain = str(datetime.timedelta(seconds=t_remain))
    rt_fac = t_position / (time.time() - t_start)
    t_resttime = t_remain / rt_fac
    s_resttime = str(datetime.timedelta(seconds=t_resttime))
    print(msg + f" (remaining stream time: {s_remain}, speed: {rt_fac:0.2}x, ETA: {s_resttime})", flush=True)

if fac > 1:
    rife = Rife(model=args.rife_model, scale=fac, gpuid=args.gpuid, num_threads=args.thread_opt)

img_prev = None
fid = -1

while True:
    fid += 1
    if not (fid << 16):
        print('.', end='', flush=True)
    frame_bytes = q_from.get()

    if frame_bytes is not None and len(frame_bytes) > 0:
        img = Image.frombytes("RGB", (width, height), frame_bytes)
        if args.control_picture and 1 == (fid % args.control_picture):
            render_cp(img.copy(), fid)

        if fac > 1:
            if img_prev is None:
                img_prev = img
                continue
            gen_img = rife.process(img_prev, img)
            q_to.put(img_prev.tobytes())
            q_to.put(gen_img.tobytes())
            # release memory sooner
            del img_prev
            del gen_img
            img_prev = img
        else:
            q_to.put(img.tobytes())
            del img

        #if 0 == (fid % 50):
            #snapshot = tracemalloc.take_snapshot()
            #print(snapshot.statistics('lineno'))
            #exit(1)
    else:
        if img_prev is not None:
            q_to.put(img_prev.tobytes())
        q_to.put(None)
        break

t1.join()
t2.join()

if has_pic_subs:
    output2 = oname_stem + ".subs_merged" + oname_ext
    dbg_run([*launcher, "mkvmerge", "-o", output2, args.output, "--no-video", "--no-audio", args.input])
    print(f"{output2} created with picture based subtitles, please review!")