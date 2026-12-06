from voice import split_tasks


def test_single_task():
    assert split_tasks("Call the bank.") == ["Call the bank"]


def test_splits_on_and_and_commas():
    assert split_tasks("Call the bank, email Sarah and finish the report") == [
        "Call the bank", "Email Sarah", "Finish the report",
    ]


def test_splits_on_sentences_and_then_also():
    assert split_tasks("Buy milk. Then book the dentist. Also renew my passport.") == [
        "Buy milk", "Book the dentist", "Renew my passport",
    ]


def test_strips_filler_phrases():
    assert split_tasks("Okay so I need to call mum and remind me to pay rent") == [
        "Call mum", "Pay rent",
    ]


def test_drops_empty_and_filler_only_pieces():
    assert split_tasks("Um, call the bank, and, uh.") == ["Call the bank"]


def test_empty_transcript():
    assert split_tasks("   ") == []


def test_load_audio_stops_at_limit(tmp_path):
    import av
    import numpy as np
    from voice import SAMPLE_RATE, load_audio

    # 10 s of tone, encoded as Ogg/Opus like a Telegram voice note
    path = tmp_path / "long.oga"
    out = av.open(str(path), "w", format="ogg")
    st = out.add_stream("libopus", rate=48000)
    t = np.arange(48000 * 10) / 48000
    pcm = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16).reshape(1, -1)
    for k in range(0, pcm.shape[1], 960):
        fr = av.AudioFrame.from_ndarray(pcm[:, k:k + 960], format="s16", layout="mono")
        fr.sample_rate = 48000
        for p in st.encode(fr):
            out.mux(p)
    for p in st.encode(None):
        out.mux(p)
    out.close()

    audio = load_audio(str(path), max_seconds=3)
    assert audio.dtype == np.float32
    assert audio.size == 3 * SAMPLE_RATE
    assert load_audio(str(path), max_seconds=60).size < 11 * SAMPLE_RATE


def test_load_audio_rejects_non_audio(tmp_path):
    import pytest
    from voice import load_audio

    bad = tmp_path / "x.oga"
    bad.write_bytes(b"not audio at all" * 100)
    with pytest.raises(Exception):
        load_audio(str(bad), max_seconds=3)
