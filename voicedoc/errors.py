"""Error classes. The split drives queue behaviour:

TransientError -> retried later with backoff (network, 408/429/5xx, timeouts).
PermanentError -> job is parked ("blocked") until the user fixes the cause
                  (bad key 401, no credit 402, bad request 400, missing ffmpeg).
"""


class VoiceDocError(Exception):
    pass


class TransientError(VoiceDocError):
    pass


class PermanentError(VoiceDocError):
    pass


class RecorderError(VoiceDocError):
    pass
