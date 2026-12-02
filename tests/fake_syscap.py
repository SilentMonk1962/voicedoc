"""Stand-in for bin/syscap: same contract (READY on stdout, finalise on SIGINT)."""
import os
import sys

print("READY", flush=True)
os.execvp("ffmpeg", ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-re", "-f", "lavfi", "-i",
                     "sine=frequency=300:sample_rate=16000", "-c:a", "aac", sys.argv[1]])
