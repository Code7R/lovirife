# LoViRife

LoViRife stands for Long Video frame interpolation using RIFE NCNN.
This is a practical approach tuned for a specific usecase:

- having some input video of 1-3 hours
- limited resources for temporary disk storage, RAM size, etc.
- electric power is costly

## Requirements

- [ffmpeg](https://ffmpeg.org)
- [rife-ncnn-vulkan](https://github.com/nihui/rife-ncnn-vulkan)
- Python 3.x

`ffmpeg` can be probably installed from the Linux distribution, like with
`apt-get install ffmpeg` for Debian and Debian-based distros. `rife-ncnn-vulkan` should be
runnable from the `$PATH`, maybe downloaded and added to personal `~/bin` folder as a symlink.

## System Requirements

- a modern CPU which can handle fast H264 encoding on many cores, like AMD Ryzen (3rd gen) or newer
- 16GB of RAM (more or less, depending on where temporary data is stored, see `-t` and `-T` options)
- a recent Vulkan compatible graphics card, see hardware requirements of `rife-ncnn-vulkan`
- an SSD for temporary data storage, with free space for roughly 5 times input size (depending on various options)  

## Usage

Call `python3 lovirife.py -h` for further information.

## Implementation notes

The script converts in multiple stages. The input video is split into multiple segments
(only the video stream is extracted), then video data is converted, then eventually the
resulting chunks are rejoined while attaching the audio and subtitle streams from the
original input.

The conversion steps requires dumping of (weakly compressed) frame images into the filesystem,
which requires a lot of space for each chunk. Therefore, the slice length should typically be short.

