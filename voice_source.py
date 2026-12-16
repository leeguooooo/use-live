"""Local utterance segmentation for use-live --voice. Never starts a microphone by default."""

import argparse, queue, sys


def utterances(chunks, threshold=0.022, quiet=6, limit=75):
    import numpy as np
    from collections import deque

    pre = deque(maxlen=3)
    active = []
    silence = 0
    overflow = False
    for chunk in chunks:
        if chunk is None:
            pre.clear()
            active = []
            silence = 0
            overflow = True
            continue
        level = float(np.sqrt(np.mean(chunk * chunk)))
        if level >= threshold:
            silence = 0
            if not active and not overflow:
                active = list(pre)
                pre.clear()
        else:
            silence += 1
        if not active and level < threshold:
            if silence >= quiet:
                overflow = False
            pre.append(chunk)
            continue
        if overflow:
            continue
        active.append(chunk)
        if len(active) > limit:
            active = []
            overflow = True
        elif silence >= quiet:
            if len(active) >= quiet + 3:
                yield np.concatenate(active)
            active = []


def main():
    import whisper

    p = argparse.ArgumentParser(description=__doc__)
    inp = p.add_mutually_exclusive_group(required=True)
    inp.add_argument("--microphone", action="store_true")
    inp.add_argument("--files", nargs="+")
    p.add_argument(
        "--model",
        required=True,
        help="path to an existing, trusted local Whisper checkpoint",
    )
    p.add_argument("--language", default="zh")
    p.add_argument("--threshold", type=float, default=0.022)
    args = p.parse_args()
    from pathlib import Path

    if not Path(args.model).is_file() or not 0 < args.threshold < 1:
        p.error("invalid model or threshold")
    import torch

    torch.set_num_threads(1)
    model = whisper.load_model(str(Path(args.model).resolve()), device="cpu")

    def emit(audio):
        result = model.transcribe(
            audio,
            language=args.language,
            fp16=False,
            temperature=0,
            condition_on_previous_text=False,
            verbose=None,
        )
        text = " ".join(result["text"].split())
        if text and len(text) <= 256:
            print(text, flush=True)

    if args.files:
        for f in args.files:
            emit(f)
        return
    import sounddevice as sd

    q = queue.Queue(20)

    def callback(data, frames, t, status):
        try:
            q.put_nowait(None if status else data[:, 0].copy())
        except queue.Full:
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
            q.put_nowait(None)

    with sd.InputStream(
        samplerate=16000, channels=1, dtype="float32", blocksize=1600, callback=callback
    ):
        for audio in utterances(chunks(q), args.threshold):
            emit(audio)


def chunks(q):
    while True:
        yield q.get()


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, BrokenPipeError):
        sys.exit(0)
