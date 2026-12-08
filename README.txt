SlideGrab on Android (free, runs on your phone, via Termux from F-Droid)

One-time setup (paste in Termux):
  pkg update && pkg install -y python ffmpeg python-numpy python-pillow
  pip install -U yt-dlp
  termux-setup-storage

Every time:
  python slidegrab.py "https://youtu.be/VIDEO_ID" -o ~/storage/downloads/lecture.pdf

If it finds too few slides:  add  --motion 0.01 --stable 2
If you get duplicate pages:  add  --dup 0.03

NO-DOWNLOAD MODE (default for links): reads YouTube's tiny preview thumbnails to find
clean slides, then fetches only those few hi-res frames. No video file is saved.
Use --download if you want the slower, more precise full-video scan.
