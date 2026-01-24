# LoViRife

LoViRife stands for Long Video frame interpolation using RIFE NCNN.

## Usecase / Goals

This is a simple practical approach, made for a specific environment, i.e.

- having some input video of 1-3 hours
- limited resources for temporary disk storage, RAM size, etc., electric power is costly
- the end result is supposed to be played on a PC (i.e. no special respect for console TV capabilities needed)
- plain console usage (no UI requirement), i.e. easy to use on remote PC

## Software Requirements

- [ffmpeg](https://ffmpeg.org)
- Python 3.x
- depending on the installation way: Python develoment tools, C development toolchain

`ffmpeg` can be probably installed from any modern Linux distribution, like with
`apt-get install ffmpeg` for Debian and Debian-based distros. `rife-ncnn-vulkan` should be
runnable from the `$PATH`, e.g. if downloaded, it may be added to personal `~/bin` folder as a symlink.

## Hardware Requirements

- a modern CPU which can handle fast H264 encoding on many cores, like AMD Ryzen (3rd gen) or newer
- 16GB of RAM (more or less, depending on where temporary data is stored, see `-t` and `-T` options)
- a recent Vulkan compatible graphics card, see hardware requirements of `rife-ncnn-vulkan`
- an SSD for temporary data storage, with free space for roughly 5 times input size (depending on various options)  

## Usage

Call `python3 lovirife.py -h` for further information.

## Known issues

For some videos:

- audio sound may become distorted. This may be connected to ffmpeg messages
  about invalid data in stream sent to muxer. Workaround: keep original sound
  streams, using "--acodec copy".
