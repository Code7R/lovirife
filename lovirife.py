#!/usr/bin/python3
#
# Little wrapper for ffmpeg and rife-ncnn-vulkan utility for high-fps
# interpolation of larger videos.
#
# Copyright (c) 2025, Eduard Bloch
# License: MIT
#

import argparse
import datetime
import os
import shlex
import subprocess
import json
import shutil
from os.path import exists as ope
from os.path import join as opj

rife_default = "rife-ncnn-vulkan"
ffmpeg = ["ffmpeg", "-y", "-loglevel", "warning"]
fac = 2
red_fac = 20
launcher = []

#cpu_cores = int(min(8, os.process_cpu_count())) # rife is SIGABRTing sometimes if we overrun it
#gpu_cores = int(min(4, cpu_cores/4))
#j_default = f"{cpu_cores}:{gpu_cores}:{cpu_cores}"
j_default = "4:4:8"
t_default = os.getenv("TMPDIR")
if not t_default:
    t_default = "/tmp"
t_default = opj(t_default, ".lvr." + os.getrandom(4).hex())

parser = argparse.ArgumentParser(description=f'Slicing video frame interpolation with FFmpeg and {rife_default}.', formatter_class=argparse.ArgumentDefaultsHelpFormatter)
parser.add_argument("-i", "--input", type=str, help=f"Input file", metavar="PATH", required=True)
parser.add_argument("-o", "--output", type=str, metavar="PATH", help=f"Output file; if none: auto-select somewhere alongside of input with a modified filename")
parser.add_argument("-t", "--temp-dir", type=str, metavar="PATH", help=argparse.SUPPRESS, required=False)
parser.add_argument("-T", "--staging-dir", type=str, metavar="PATH", help=f"Location to store temporary files")
#parser.add_argument("--keep-staging", action=argparse.BooleanOptionalAction, default=False, help=f"Choose to not erase intermediate compressed chunks")
parser.add_argument("-r", "--resume", action=argparse.BooleanOptionalAction, default=False, help=f"Skip some expensive tool calls if the output file already exists. DANGEROUS! Changed parameters might be overlooked!")
parser.add_argument("-j", "--thread-opt", default=j_default, help=f"Thread count hint for {rife_default}")
parser.add_argument("-S", "--slice-len", type=int, default=60, metavar='SECS', help=f"Slice length in seconds")
parser.add_argument("-b", "--begin", type=int, default=0, metavar='STARTSEC', help=f"Position where to begin the processing")
parser.add_argument("-e", "--end", type=int, default=0, metavar='ENDSEC', help=f"Position to stop processing")
parser.add_argument("-m", "--rife-model", default="rife-v4.6", metavar='NN', help=f"RIFE NN model, passed directly to {rife_default}")
parser.add_argument("-a", "--abr", default="112k", type=str, metavar="BITRATE", help="Output bitrate for stereo audio streams, -1 for defaults")
parser.add_argument("-A", "--sabr", default="160k", type=str, metavar="BITRATE", help="Output bitrate for surround audio streams, -1 for defaults")
#parser.add_argument("--args-video", type=str, default="", help="Custom arguments to the output encoding command; follows shell rules and leading - should be quoted")
parser.add_argument("-Q", "--video-quality", default=-1, type=str, metavar="BITRATE", help="Reduction factor determining video quality or -1: auto-select based on frame size")
parser.add_argument("-d", "--debug", action=argparse.BooleanOptionalAction, default=False, help=f"Display additional information for debugging")
parser.add_argument("-l", "--launch-cmd", type=str, default="nice -n18", help=f"Launcher command which wraps the calls while modifying their system behavior, like reducing process priority")
args = parser.parse_args()

oname_stem, oname_ext = os.path.splitext(os.path.basename(args.input))
if not args.output:
    args.output = opj(os.path.dirname(args.input), f"{oname_stem}.INTERPOLATED{oname_ext}")
if not args.staging_dir:
    args.staging_dir = opj(os.path.dirname(args.input), f"{oname_stem}.chunks")
#if args.encoding_args:
#    args.encoding_args = shlex.split(args.encoding_args)

args.staging_dir = os.path.normpath(args.staging_dir)

if args.launch_cmd:
    launcher = shlex.split(args.launch_cmd)

os.makedirs(args.staging_dir, exist_ok=True)
#os.makedirs(args.temp_dir, exist_ok=True)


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


def in_sdir(x:str):
    return opj(args.staging_dir, x.rstrip())


#def read_ichunk_list():
#    return map(lambda y: y.rstrip(), open(ichunk_list_path).readlines())


ochunk_list_path = in_sdir("list.txt")
ichunk_list_path = in_sdir("ichunk_list.txt")

print(f"Encoding {args.input} to {args.output}; staging dir: {args.staging_dir}/, temp dir: {args.temp_dir}/")

probeCmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", "-print_format", "json", args.input]
probeResult = subprocess.run(probeCmd, stdout=subprocess.PIPE, text=True)
with open(opj(args.staging_dir, "ffprobe.json"), "wt") as fh:
    print(probeResult.stdout, file=fh)
probed = json.loads(probeResult.stdout)

print("Inspecting input streams...")
fps_orig = fps_high = 0.0
audio_map_and_enc = []
width = height = 1

layout_workaround = False

for l in probed['streams']:
    ct = l.get('codec_type', '')
    if ct == 'audio':
        has_audio = True
        if not audio_map_and_enc:
            audio_map_and_enc = ["-c:a", "libopus", "-map", "1:a"]
        a_index = int(l['index']) - 1  # after video stream
        if l.get("channels", 2) < 3 and args.abr != "-1":
            audio_map_and_enc += [f"-b:a:{a_index}", args.abr]
        if l.get("channels", 2) > 2 and args.sabr != "-1":
            audio_map_and_enc += [f"-b:a:{a_index}", args.sabr]
            layout_workaround |= "side" in l.get("channel_layout", "")
    if ct == 'video':
        if "r_frame_rate" in l:
            fps_orig = l["r_frame_rate"]
            if isinstance(fps_orig, str):
                if "/" in fps_orig:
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
                red_fac = 15 + max(min(xmod, 5), 0)
        if "width" in l:
            width = int(l["width"])

# size of the frame in yuv_420p representation
frame_size = width * height * 3 / 2

if layout_workaround:
    print("Applying workaround for Opus with alternative AC-3 channel layout (side), by upmixing to regular 5.1 layout")
    audio_map_and_enc += ["-ac", "6"]

assert fps_high, "Unable to calculate interpolated FPS value"
# base command to convert input data
ex_cmd = launcher + ffmpeg + ["-i", args.input, "-fps_mode", "passthrough"]
if args.begin:
    ex_cmd += ["-ss", str(datetime.timedelta(seconds=float(args.begin)))]
if args.end:
    ex_cmd += ["-to", str(datetime.timedelta(seconds=float(args.end)))]

#print(f"Pre-extracting subs and/or metadata...")
#meta_source = in_sdir("xtracks.mkv")
#if args.resume and ope(meta_source):
#    print(f"{meta_source} found and --resume is set, skipping...")
#else:
#    dbg_run(ex_cmd + ["-map", "0:s?", "-map_chapters", "0", "-map_metadata", "0", "-c:s", "copy", meta_source])

#print("Cutting Video data into input chunks...")
#if args.resume and ope(ichunk_list_path) and all(map(lambda ic: ope(in_sdir(ic)), read_ichunk_list())):
#    print(f"--resume was set and all chunks were found")
#else:
#    dbg_run(ex_cmd + ["-c:v", "copy",
#                      "-acodec", "pcm_f32le",
#
#                      "-segment_time", f"{args.slice_len}",
#                      "-f", "segment",
#                      "-segment_list", ichunk_list_path,
#                      "-reset_timestamps", "1",
#
#                      "-map", "0:v",
#                      "-map", "0:a",
#                      opj(args.staging_dir, f"ichunk_%03d.mkv")])
#
#chunklist = open(ochunk_list_path, "wt")

import asyncio

dec_cmd = [*ex_cmd, "-f", "image2pipe", "-pix_fmt", "yuv420p", "-vcodec", "rawvideo", "-",]
dbg_log(dec_cmd)

enc_cmd = [*launcher, *ffmpeg, "-framerate", str(fps_high), "-f", "rawvideo",
           "-pixel_format", "yuv420p",
           "-s", f"{width}x{height}",
           "-i", "-",
           "-i", args.input,
           #    "-map", "1:a",
           #    "-c:a", "copy",
           "-map_chapters", "1",
           "-map_metadata", "1",
           "-map", "0:v",
           "-map", "1:s",
           *audio_map_and_enc,
           #               *args.encoding_args,
           "-c:v", "libx264",
           "-c:s", "copy",
           "-pix_fmt", "yuv420p",
           "-crf", f"{red_fac}",
           args.output]
dbg_log(enc_cmd)


async def encode_pipeline():
    p1 = await asyncio.create_subprocess_exec(*dec_cmd, stdout=asyncio.subprocess.PIPE)
    p2 = await asyncio.create_subprocess_exec(*enc_cmd, stdin=asyncio.subprocess.PIPE)

    async def pipe_stream():
        iframe_buf = bytearray()
        try:
            while True:
                if len(iframe_buf) < frame_size:
                    chunk = await p1.stdout.read(10*frame_size)
                    if not chunk:
                        break
                    iframe_buf.append(chunk)
                if len(iframe_buf) >= frame_size:
                    p2.stdin.write(iframe_buf[0:frame_size])
                    await p2.stdin.drain()
                    # XXX: simplify the slicing, no need to copy slices around
                    iframe_buf = iframe_buf[frame_size:]
        finally:
            p2.stdin.close()

    await asyncio.gather(pipe_stream(), p1.wait(), p2.wait())


async def main():
    output = await encode_pipeline()

asyncio.run(main())

#for icname in read_ichunk_list():
#    ocname = f"o_{icname}"
#    bname = os.path.splitext(icname)[0]
#    ifram_dir = opj(args.temp_dir, f"iframes_{bname}")
#    ofram_dir = opj(args.temp_dir, f"oframes_{bname}")
#    # put into staging dir and add relative filenames there
#    path_i_chunk = in_sdir(icname)
#    path_o_chunk = in_sdir(ocname)
#    print(f"file '{ocname}'", file=chunklist, flush=True)
#    if args.resume and ope(path_o_chunk):
#        print(f"{path_o_chunk} found and --resume is set, skipping conversion...")
#        continue
#    for x in ifram_dir, ofram_dir:
#        os.makedirs(x, exist_ok=True)
#    print(f"Dumping frames from {icname}...")
#    dbg_run(launcher + ffmpeg + ["-i", path_i_chunk, f"{ifram_dir}/frame_%06d.png"])
#    print(f"Encoding interpolated frames for {icname}...")
#    dbg_run(launcher + [rife_default, "-i", ifram_dir, "-o", ofram_dir, "-m", args.rife_model,
#                        "-j", args.thread_opt])
#    print(f"Reencoding {icname} result to MPEG...")
#    cmd = ffmpeg + ["-framerate", str(fps_high),
#                    "-i", f"{ofram_dir}/%08d.png",
#                    "-i", path_i_chunk,
#                    "-map", "0:v",
#                    "-map", "1:a",
#                    "-c:a", "copy",
#                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
#                    "-crf", f"{red_fac}",
#                    path_o_chunk]
#    dbg_run(launcher + cmd)
#    for x in ifram_dir, ofram_dir:
#        shutil.rmtree(x)

#chunklist.close()

#if args.resume and ope(args.output):
#    print(f"{args.output} exists and --resume set, skipping...")
#else:
#    print(f"Combining processed chunks to {args.output}...")
#    cmd = ffmpeg + ["-f", "concat", "-safe", "0", "-i", ochunk_list_path, "-i", meta_source,
#                    "-c:v", "copy",
#                    "-c:s", "copy",
#                    "-map", "0:v",
#                    "-map", "1:s?",
#                    "-map_chapters", "1",
#                    "-map_metadata", "1"] + audio_map
#    dbg_run(launcher + cmd + [args.output])
