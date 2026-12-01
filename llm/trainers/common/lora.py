"""GPU step: trains a LoRA adapter with Unsloth and exports a GGUF.
train.py runs this as its own process so all GPU memory is freed afterwards."""
import json
import sys
from pathlib import Path


def encode(tokenizer, messages, max_len):
    """Tokenize one example; only the assistant's answer counts toward the loss.
    Returns None if it is too long (never cut it: the answer would be lost)."""
    prompt = tokenizer.apply_chat_template(messages[:-1], tokenize=False, add_generation_prompt=True)
    full = tokenizer.apply_chat_template(messages, tokenize=False)
    p = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    f = tokenizer(full, add_special_tokens=False)["input_ids"]
    if len(f) > max_len or f[:len(p)] != p:
        return None
    return {"input_ids": f, "labels": [-100] * len(p) + f[len(p):]}


def main(run_dir):
    from unsloth import FastLanguageModel   # must be imported before transformers
    import torch
    from transformers import Trainer, TrainingArguments

    run = Path(run_dir)
    sp = json.loads((run / "spec.json").read_text(encoding="utf-8"))
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=sp["base_model"], max_seq_length=sp["max_seq_length"], load_in_4bit=True)

    with open(run / "train.jsonl", encoding="utf-8") as f:
        rows = [json.loads(line)["messages"] for line in f]
    examples = [e for e in (encode(tokenizer, m, sp["max_seq_length"]) for m in rows) if e]
    print(f"{len(examples)} examples ({len(rows) - len(examples)} skipped: longer than max_seq_length)")
    if not examples:
        sys.exit("No usable examples.")

    def collate(batch):
        longest = max(len(b["input_ids"]) for b in batch)

        def pad(values, fill):
            return torch.tensor([v + [fill] * (longest - len(v)) for v in values])

        return {"input_ids": pad([b["input_ids"] for b in batch], tokenizer.pad_token_id),
                "attention_mask": pad([[1] * len(b["input_ids"]) for b in batch], 0),
                "labels": pad([b["labels"] for b in batch], -100)}

    model = FastLanguageModel.get_peft_model(
        model, r=sp["lora_rank"], lora_alpha=sp["lora_rank"],
        use_gradient_checkpointing="unsloth", random_state=0)
    bf16 = torch.cuda.is_bf16_supported()
    args = TrainingArguments(
        output_dir=str(run / "checkpoints"), per_device_train_batch_size=1,
        gradient_accumulation_steps=sp["grad_accumulation"], num_train_epochs=sp["epochs"],
        learning_rate=sp["learning_rate"], logging_steps=5, save_strategy="no",
        report_to="none", bf16=bf16, fp16=not bf16, remove_unused_columns=False)
    Trainer(model=model, args=args, train_dataset=examples, data_collator=collate).train()

    model.save_pretrained(str(run / "adapter"))
    tokenizer.save_pretrained(str(run / "adapter"))
    model.save_pretrained_gguf(str(run / "merged"), tokenizer,
                               quantization_method=sp["quantization"])


if __name__ == "__main__":
    main(sys.argv[1])