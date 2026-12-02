import warnings

# Detached recorder children are intentionally never wait()ed by the test process.
warnings.simplefilter("ignore", ResourceWarning)
