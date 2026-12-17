"""Training samples are extracted from real log text, without guessing totals."""
import pytest

from octopus.training import parse_training_metrics


EMPTY = dict(loss=None, step=None, total_steps=None, epoch=None, total_epochs=None, progress_pct=None)


@pytest.mark.parametrize(("text", "values"), [
    ("step 6140/10000   loss 0.8123   125 samples/s", dict(step=6140, total_steps=10000, loss=0.8123, progress_pct=61.4)),
    ("[rank0] Epoch [3/10] Step [42/200] train_loss: 3.6e-04",
     dict(epoch=3, total_epochs=10, step=42, total_steps=200, loss=0.00036, progress_pct=21)),
    ("Epoch [3/10]", dict(epoch=3, total_epochs=10, progress_pct=30)),
    ('{"global_step": 15, "max_steps": 120, "train/loss": 0, "epoch": 0.25, "num_train_epochs": 2}',
     dict(step=15, total_steps=120, loss=0, epoch=0.25, total_epochs=2, progress_pct=12.5)),
    ("{'loss': 0.312, 'grad_norm': 1.2, 'learning_rate': 2e-5, 'epoch': 1.41}",
     dict(loss=0.312, epoch=1.41)),
    ("progress: 59.5%  Loss=-.25", dict(progress_pct=59.5, loss=-0.25)),
    ('{"progress_pct": 17, "step": 5}', dict(step=5, progress_pct=17)),
    ("step 333 loss 2.4e-6  accuracy 96%", dict(step=333, loss=0.0000024)),
    ("\x1b[32mstep=0\x1b[0m loss=0", dict(step=0, loss=0)),
])
def test_supported_training_formats(text, values):
    assert parse_training_metrics(text) == {**EMPTY, **values}


def test_tqdm_overwrites_and_log_records_use_last_reported_values():
    text = (
        "Train:  18%|█▊        | 18/100 [00:09<00:41, 2it/s, loss=1.2]\r"
        "Train:  20%|██        | 20/100 [00:10<00:40, 2it/s]\n"
        "{'loss': 0.91, 'epoch': 0.2}\n"
        "Eval: 100%|██████████| 9/9 [00:02<00:00, 4it/s, loss=0.05]\n"
        "val_loss=0.1  eval_loss=0.2  loss_scale=64\n"
    )
    assert parse_training_metrics(text) == {**EMPTY, "step": 20, "total_steps": 100,
                                            "loss": 0.91, "epoch": 0.2, "progress_pct": 20}


@pytest.mark.parametrize("text", [
    "", "CUDA OOM GPU 0, used 88%", "loss_scale: 400 eval_loss=9 val_loss=10 validation/loss=11",
    "validation loss: 0.3", "Downloading: 55%|█████| 55/100 [00:00<00:01, 34MB/s]",
    "loss: NaN loss=-inf train_loss=1e999 loss=5.8e- loss=1.2.3",
    "progress 104% step=-1 epoch=-3 total_steps=0 total_epochs=0",
])
def test_no_invented_or_nonfinite_metrics(text):
    assert parse_training_metrics(text) == EMPTY


def test_totals_retained_until_restart_without_carrying_over_previous_run():
    text = 'step=80/100 loss=0.49\n{"step":85}\n'
    assert parse_training_metrics(text) == {**EMPTY, "step": 85, "total_steps": 100, "loss": 0.49, "progress_pct": 85}
    assert parse_training_metrics(text + "step=1") == {**EMPTY, "step": 1}
    assert parse_training_metrics(text + "step=1/5 loss=1.3") == {**EMPTY, "step": 1, "total_steps": 5,
                                                               "loss": 1.3, "progress_pct": 20}


def test_step_counter_beyond_reported_total_drops_obsolete_denominator():
    assert parse_training_metrics("Step 8/10\nStep 11 loss 0.2") == {**EMPTY, "step": 11, "loss": 0.2}


def test_training_fields_survive_mixed_train_and_validation_reports():
    text = 'Epoch 5/20 Train Loss: 0.24 Val Loss: 0.18\nvalidation loss: 0.21'
    assert parse_training_metrics(text) == {**EMPTY, "epoch": 5, "total_epochs": 20, "loss": 0.24,
                                            "progress_pct": 25}
