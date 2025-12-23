#!/usr/bin/python

import argparse
import datetime
import os
import shlex
import subprocess
import json
import shutil

rife_default = "rife-ncnn-vulkan"
ffmpeg = ["ffmpeg", "-y"]
fac = 2

cpu_cores = int(min(8, os.process_cpu_count())) # rife is SIGABRTing sometimes if we overrun it
gpu_cores = int(min(4, cpu_cores/4))
j_default = f"{cpu_cores}:{gpu_cores}:{cpu_cores}"
t_default = os.getenv("TMPDIR")
if not t_default:
    t_default = "/tmp"
t_default = os.path.join(t_default, ".lvr." + os.getrandom(4).hex())

parser = argparse.ArgumentParser(description=f'Slicing video frame interpolation with FFmpeg and {rife_default}.')
parser.add_argument("-i", "--input", type=str, help=f"Input file", required=True)
parser.add_argument("-o", "--output", type=str, metavar="OFILE", help=f"Output file; default: auto-select, alongside of input with custom suffix; or if a folder specified: store the result therein")
parser.add_argument("-t", "--temp-dir", type=str, help=f"Temporary frame data location, should be large enough to store PNG versions of input and output frames for SLICESECS; default: auto-guessed, like {t_default}", default=t_default)
parser.add_argument("-T", "--staging-dir", type=str, help=f"Folder to store partly recoded chunks; should have enough space to contain as much data as the result file; default: choose something alongside OFILE")
parser.add_argument("--keep-staging", action=argparse.BooleanOptionalAction, default=False, help=f"Choose to not erase intermediate compressed chunks (default: erase them)")
parser.add_argument("-r", "--resume", action=argparse.BooleanOptionalAction, default=False, help=f"Skip tool calls if the output file already exists. DANGEROUS! Changed parameters might be overlooked!")
parser.add_argument("-j", "--thread-opt", default=j_default, help=f"Thread count hint for {rife_default}, default: auto-selected, currently {j_default}")
parser.add_argument("-S", "--slice-len", type=int, default=60, metavar='SLICESECS', help=f"Slice length in seconds, default: 60")
parser.add_argument("-b", "--begin", type=int, default=0, metavar='STARTSEC', help=f"Position where to begin the processing")
parser.add_argument("-e", "--end", type=int, default=0, metavar='ENDSEC', help=f"Position to stop processing")
parser.add_argument("-m", "--rife-model", default="rife-v4.6", metavar='MODEL', help=f"RIFE NN model, passed directly to {rife_default}, default: rife-v4.6")
parser.add_argument("-d", "--debug", action=argparse.BooleanOptionalAction, default=False, help=f"Display additional information for debugging")
args = parser.parse_args()


def dbg_run(cmd):
    if args.debug:
        print("D: " + shlex.join(cmd))
    subprocess.run(cmd, check=True)


if not args.output:
    oname_stem, oname_ext = os.path.splitext(os.path.basename(args.input))
    args.output = os.path.join(os.path.dirname(args.input), f"{oname_stem}.INTERPOLATED{oname_ext}")

if not args.staging_dir:
    args.staging_dir = args.output + ".chunks"

args.staging_dir = os.path.normpath(args.staging_dir)

print(f"Encoding {args.input} to {args.output}; staging dir: {args.staging_dir}/, temp dir: {args.temp_dir}/")

probeCmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", "-print_format", "json", args.input]
probeResult = subprocess.run(probeCmd, stdout=subprocess.PIPE, text=True)
probed = json.loads(probeResult.stdout)

os.makedirs(args.staging_dir, exist_ok=True)
os.makedirs(args.temp_dir, exist_ok=True)

print("Inspecting input streams...")
has_audio=False
has_subs=False
fps_orig = 0.0

for l in probed['streams']:
    ct = l.get('codec_type', '')
    has_audio |= (ct == 'audio')
    has_subs |= (ct == 'subtitle')
    if ct == 'video' and "r_frame_rate" in l:
        fps_orig = l["r_frame_rate"]
        if isinstance(fps_orig, str):
            if "/" in fps_orig:
                num, den = fps_orig.strip().split("/")
                fps_orig = float(num) / float(den)
                fps_high = f"{float(num)*fac} / {float(den)}"
            else:
                fps_orig = float(fps_orig)
                fps_high = fps_orig * fac

aux_source = ""

if args.end:
    videoEnd = float(args.end)
else:
    videoEnd = float(probed['format']['duration'])
    aux_source = args.input

if args.begin:
    pos = float(args.begin)
else:
    pos = 0.0
    aux_source = args.input

if not aux_source and (has_audio or has_subs):
    print(f"Pre-extracting audio and/or subtitles for the specified region")
    cmd = ffmpeg + ["-i", args.input,
           "-ss", str(datetime.timedelta(seconds=pos)),
           "-to", str(datetime.timedelta(seconds=videoEnd)), "-vsync", "0"]
    if has_audio:
        cmd.extend(["-c:a", "copy", "-map", "0:a"])
    if has_subs:
        cmd.extend(["-c:s", "copy", "-map", "0:s"])
    aux_source = os.path.join(args.staging_dir, "xtracks.mkv")
    if args.resume and os.path.exists(aux_source):
        print(f"{aux_source} found and --resume is set, skipping...")
    else:
        cmd.append(aux_source)
        dbg_run(cmd)

chunk_list_path = os.path.join(args.staging_dir, "list.txt")
chunklist = open(chunk_list_path, "wt")

while pos < videoEnd:
    pos_end = pos + args.slice_len
    idir = os.path.join(args.temp_dir, f"iframes_{pos}")
    odir = os.path.join(args.temp_dir, f"oframes_{pos}")
    cname = f"chunk_{pos}.mkv"
    chunk = os.path.join(args.staging_dir, cname)
    print(f"file '{cname}'", file=chunklist)
    chunklist.flush()

    if args.resume and os.path.exists(chunk):
        print(f"{chunk} found and --resume is set, skipping conversion...")
        pos = pos_end
        continue

    for x in idir, odir:
        os.makedirs(x, exist_ok=True)

    cmd = ffmpeg + ["-i", args.input, "-ss", str(datetime.timedelta(seconds=pos)), "-to",
                     str(datetime.timedelta(seconds=pos_end)), "-vsync", "0", f"{idir}/frame_%06d.png"]
    dbg_run(cmd)
    cmd = [rife_default, "-i", idir, "-o", odir, "-m", args.rife_model, "-j", args.thread_opt]
    dbg_run(cmd)
    cmd = ffmpeg + ["-framerate", str(fps_high), "-i", f"{odir}/%08d.png", "-crf", "20", "-c:v", "libx264",
                       "-pix_fmt", "yuv420p", chunk]
    dbg_run(cmd)
    for x in idir, odir:
        shutil.rmtree(x)
    pos = pos_end

chunklist.close()

cmd = ffmpeg + ["-f", "concat", "-safe", "0", "-i", chunk_list_path]
if has_audio or has_subs:
    cmd.extend(["-i", aux_source])
cmd.extend(["-c", "copy", "-map", "0:v"])
if has_audio:
    cmd.extend(["-map", "1:a"])
if has_subs:
    cmd.extend(["-map", "1:s"])
cmd.append(args.output)
dbg_run(cmd)
