"""Stand-in for syscap when Screen Recording is denied."""
import sys

sys.stderr.write("ERROR: screen capture declined or failed to start: permission denied\n")
sys.exit(3)
