
import os
from re import S
import subprocess
from cv2 import line
from transformers import Trainer, TrainingArguments
from transformers.trainer_utils import EvalLoopOutput

import torch
from typing import Dict, Union, Any
import torch.nn.functional as F
from dataclasses import dataclass, field
import torch.distributed as dist


@dataclass
class CustomTrainingArguments(TrainingArguments):
    diff_loss_weight: float = field(default=1.0, metadata={"help": "Weight for diff loss"})
    line_weight: int = field(default=1, metadata={"help": "Weight for line diff"})
    token_weight: int = field(default=1, metadata={"help": "Weight for token diff"})

    def __post_init__(self):
        super().__post_init__()
        print(f"diff_loss_weight: {self.diff_loss_weight}")


class DiffSFTTrainer(Trainer):
    def __init__(self, *args, **kwargs):
        
        super().__init__(*args, **kwargs)

        
    def compute_loss(self, model, inputs, return_outputs=False, num_items_in_batch=None):

        
        type_ids = inputs.pop('type_ids')
        if len(type_ids.shape) == 1:
            type_ids = type_ids.view(-1, 1)
       
        correct_outputs = model(
            input_ids=inputs['correct_input_ids'],
            attention_mask=inputs['correct_attention_mask'],
        )
        correct_logits = correct_outputs.logits
        
        wrong_outputs = model(
                input_ids=inputs['wrong_input_ids'],
                attention_mask=inputs['wrong_attention_mask'],
            )
        wrong_logits = wrong_outputs.logits

        correct_labels = inputs['correct_labels']
        shift_correct_logits = correct_logits[..., :-1, :].contiguous()
        shift_correct_labels = correct_labels[..., 1:].contiguous()
        shift_wrong_logits = wrong_logits[..., :-1, :].contiguous()

        
        batch_size = correct_logits.size(0)
        seq_length = shift_correct_logits.size(1)
        vocab_size = correct_logits.size(-1)
        
        correct_token_diff_mask = inputs['good_token_diff_mask'][:, 1:].view(batch_size, seq_length)
        wrong_token_diff_mask = inputs['bad_token_diff_mask'][:, 1:].view(batch_size, seq_length)
        correct_line_diff_mask = inputs['good_line_diff_mask'][:, 1:].view(batch_size, seq_length)
        wrong_line_diff_mask = inputs['bad_line_diff_mask'][:, 1:].view(batch_size, seq_length)
        

        correct_diff_mask = 1 * correct_token_diff_mask + 1 * correct_line_diff_mask
        wrong_diff_mask = 1 * wrong_token_diff_mask + 1 * wrong_line_diff_mask
        
        pair_correct_labels = inputs['correct_labels'][:, 1:].contiguous()
        pair_wrong_labels = inputs['wrong_labels'][:, 1:].contiguous()
    
        correct_probs = F.softmax(shift_correct_logits, dim=-1)
        wrong_probs = F.softmax(shift_wrong_logits, dim=-1)
        valid_correct_mask = (pair_correct_labels >= 0) 
        valid_wrong_mask = (pair_wrong_labels >= 0)
    

        pair_correct_labels = torch.where(valid_correct_mask, pair_correct_labels, torch.zeros_like(pair_correct_labels))
        pair_wrong_labels = torch.where(valid_wrong_mask, pair_wrong_labels, torch.zeros_like(pair_wrong_labels))

        correct_token_probs = torch.gather(
            correct_probs.view(-1, vocab_size),
            1,
            pair_correct_labels.view(-1, 1)
        ).view(batch_size, seq_length)
        
        wrong_token_probs = torch.gather(
            wrong_probs.view(-1, vocab_size),
            1,
            pair_wrong_labels.view(-1, 1)
        ).view(batch_size, seq_length)
        

        correct_masked_probs = correct_token_probs * correct_diff_mask
        wrong_masked_probs = wrong_token_probs * wrong_diff_mask

        correct_probs_mean = []
        wrong_probs_mean = []
        
        for b in range(batch_size):
            correct_batch = correct_masked_probs[b][correct_masked_probs[b] != 0].mean()
            wrong_batch = wrong_masked_probs[b][wrong_masked_probs[b] != 0].mean()
            
            correct_probs_mean.append(correct_batch if not correct_batch.isnan() else torch.ones_like(correct_batch))
            wrong_probs_mean.append(wrong_batch if not wrong_batch.isnan() else torch.zeros_like(wrong_batch))
        
        correct_probs_mean = torch.stack(correct_probs_mean)  
        wrong_probs_mean = torch.stack(wrong_probs_mean)     
        
        eps = 1e-6
        diff_ratio = (correct_probs_mean - wrong_probs_mean) / (wrong_probs_mean + correct_probs_mean + eps)

        similarity =  (2 - torch.abs(diff_ratio))   #[1,2]

        token_weights = torch.ones_like(correct_diff_mask, dtype=torch.float)


        diff_positions = (correct_diff_mask > 0)

        base_weight = 1.0

        similarity_expanded = similarity.unsqueeze(1).expand(-1, correct_diff_mask.size(1))
        token_weights[diff_positions] = base_weight * similarity_expanded[diff_positions] * correct_diff_mask[diff_positions]

        valid_tokens = (pair_correct_labels != -100)
        token_weights = token_weights * valid_tokens
        

        loss_fct = torch.nn.CrossEntropyLoss(reduction='none', ignore_index=-100)

        per_token_loss = loss_fct(
            shift_correct_logits.view(-1, shift_correct_logits.size(-1)),
            shift_correct_labels.view(-1)
        )
        weighted_loss = (per_token_loss * token_weights.view(-1))
        valid_token_count = (pair_correct_labels != -100).sum()
        total_loss = weighted_loss.sum() / valid_token_count
        
        if return_outputs:
            return total_loss, {
                'correct_outputs': correct_outputs,
                'wrong_outputs': wrong_outputs,
                'total_loss': total_loss.detach()
            }
        return total_loss




