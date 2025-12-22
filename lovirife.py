#!/usr/bin/python

import argparse
import datetime
import os
import subprocess
import json
import shutil

rife_default = "rife-ncnn-vulkan"
fac = 2

cpu_cores = os.process_cpu_count()
gpu_cores = min(4, cpu_cores/4)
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
parser.add_argument("-j", "--thread-opt", default=j_default, help=f"Thread count hint for {rife_default}, default: auto-selected, currently {j_default}")
parser.add_argument("-S", "--slice-len", type=int, default=60, metavar='SLICESECS', help=f"Slice length in seconds, default: 60")
parser.add_argument("-b", "--begin", type=int, default=0, metavar='STARTSEC', help=f"Position where to begin the processing")
parser.add_argument("-e", "--end", type=int, default=0, metavar='ENDSEC', help=f"Position to stop processing")
parser.add_argument("-m", "--rife-model", default="rife-v4.6", metavar='MODEL', help=f"RIFE NN model, passed directly to {rife_default}, default: rife-v4.6")
args = parser.parse_args()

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

if args.end:
    videoEnd = float(args.end)
else:
    videoEnd = float(probed['format']['duration'])

if args.begin:
    pos = float(args.begin)
else:
    pos = 0.0

# to pick audio and subtitle streams from the origin input later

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
            else:
                fps_orig = float(fps_orig)


chunk_list_path = os.path.join(args.staging_dir, "list.txt")
chunklist = open(chunk_list_path, "wt")

while pos < videoEnd:
    idir = os.path.join(args.temp_dir, f"iframes_{pos}")
    odir = os.path.join(args.temp_dir, f"oframes_{pos}")

    for x in idir, odir:
        os.makedirs(x, exist_ok=True)

    cname = f"chunk_{pos}.mkv"
    print(cname, file=chunklist)
    pos_end = pos + args.slice_len
    subprocess.run(["ffmpeg", "-i", args.input,
                    "-ss", str(datetime.timedelta(seconds=pos)),
                    "-to", str(datetime.timedelta(seconds=pos_end)), "-vsync", "0", f"{idir}/frame_%06d.png"],
                   check=True)
    subprocess.run([rife_default, "-i", idir, "-o", odir, "-m", args.rife_model, "-j", args.thread_opt], check=True)
    subprocess.run(["ffmpeg", "-framerate", str(float(fac) * fps_orig,),
                    "-i", f"{odir}/%08d.png",
                    "-crf", "20", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    os.path.join(args.staging_dir, cname)], check=True)
    for x in idir, odir:
        shutil.rmtree(x)
    pos = pos_end


chunklist.flush()
chunklist.close()



# time ~/Downloads/rife-ncnn-vulkan-20221029-ubuntu/rife-ncnn-vulkan -i input_frames -o output_frames -m rife-v4.6 -j `nproc`:4:`nproc`

# ffmpeg -framerate 48 -i output_frames/%08d.png -i audio.mkv -c:a copy -crf 20 -c:v libx264 -pix_fmt yuv420p output2.mkv