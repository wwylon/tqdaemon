# Wrapping training and eval tools

Any command works with `tq run`. Declare what the run needs and the queue waits until it fits.

```bash
tq run --ram 24 --vram 20 -- accelerate launch train.py --config cfg.yaml
tq run --ram 16 --vram 12 -- lm_eval --model hf --model_args pretrained=./out --tasks hellaswag
tq run --ram 24 --vram 16 -- python train_unsloth.py
```

These are examples, not tested recipes: check each tool's flags in its own documentation.

For long runs, use a task YAML so the run can be bounded to a time window and restarted:

```yaml
task_id: finetune
command: accelerate
args: [launch, train.py, --config, cfg.yaml]
resources: {ram_gib: 24, gpu_vram_gib: 20}
run_window: "22:00-07:00"
```

To resume after a restart the script has to save checkpoints; see the
[task script cookbook](../agents/task-script-cookbook.md). All fields: [task standards](../task_standards.md).
