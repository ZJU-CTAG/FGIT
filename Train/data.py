import token
from urllib import response
from cv2 import line
from datasets import Dataset as HFDataset
from datasets import concatenate_datasets
from transformers import PreTrainedTokenizer
from torch.utils.data import Dataset, DataLoader,Sampler
from typing import List, Dict, Optional, Tuple
from collections import defaultdict
import random
from dataclasses import dataclass
from functools import partial
import torch
import re
from multiprocessing import Pool
from tqdm import tqdm
import numpy as np
import os
import multiprocessing as mp



Prompt_1 = """You are an exceptionally intelligent coding assistant that consistently delivers accurate and reliable responses to user instructions.

@@ Instruction
{instruction}

@@ Response
{response}"""
Prompt_2 = """You are an exceptionally intelligent coding assistant that consistently delivers accurate and reliable <Code> according to <NL_Description>

<NL_Description>
{instruction}

<Code>
{response}"""


    



class PairGeneralSampler(Sampler):
    def __init__(self, dataset, batch_size):
        self.dataset = dataset
        self.batch_size = batch_size
        assert batch_size % 2 == 0
        
    def __iter__(self):
        indices = list(range(len(self.dataset)))
        indices = indices[:(len(indices) // self.batch_size) * self.batch_size]
        
        batches = np.array(indices).reshape(-1, self.batch_size)
        np.random.shuffle(batches)
        
        return iter(batches.flatten().tolist())
    
    def __len__(self):
        return len(self.dataset)


@dataclass
class DataCollatorForDiffSFT:
    tokenizer: PreTrainedTokenizer
    
    def __call__(self, features: List[Dict]) -> Dict[str, torch.Tensor]:

        batch = defaultdict(list)
        for feature in features:
            
            batch['correct_input_ids'].append(feature['correct_input_ids'])
            batch['correct_labels'].append(feature['correct_labels'])
            batch['correct_attention_mask'].append(feature['correct_attention_mask'])
            batch['good_line_diff_mask'].append(feature['good_line_diff_mask'])
            batch['good_token_diff_mask'].append(feature['good_token_diff_mask'])

            
            
            batch['wrong_input_ids'].append(feature['wrong_input_ids'])
            batch['wrong_labels'].append(feature['wrong_labels'])
            batch['wrong_attention_mask'].append(feature['wrong_attention_mask'])
            batch['bad_line_diff_mask'].append(feature['bad_line_diff_mask'])
            batch['bad_token_diff_mask'].append(feature['bad_token_diff_mask'])
            
            batch['refine_input_ids'].append(feature['refine_input_ids'])
            batch['refine_labels'].append(feature['refine_labels'])
            batch['refine_attention_mask'].append(feature['refine_attention_mask'])

            batch['type_ids'].append(feature['type_ids'])
        
        return {k: torch.tensor(v) for k, v in batch.items()}


def format_example(example: Dict,code_type: str) -> Dict:
    if code_type=='good':
        if 'Simulate the Execution:' in example['question']:
            example[f"{code_type}_text"] =example['question']+'\n'+example[code_type].strip()
            return (example,1)
        elif 'Deduce the Semantic Constraints:' in example['question']:
            example[f"{code_type}_text"] =example['question']+'\n'+example[code_type].strip()
            return (example,2)

    text = Prompt.format(instruction=example['question'].strip(),response=example[code_type.strip()].strip())
    example[f"{code_type}_text"] =text
    return (example,0)

def format_refine(example):
    if example['bad'] != '':
        text = Prompt.format(instruction=example['bad_description'],response=example['bad'])
    else:
        example['bad_description']=''
        text = Prompt.format(instruction='',response=example['bad'])
    example['refind_text'] = text
    return example
    


def generate_labels_and_masks(tokens: List[int], answer_start: int, pad_token_id: int) -> Tuple[List[int], List[bool]]:
    labels = [-100]  
    code_mask = [False] 
    
    labels.extend(
        [-100 if (i < answer_start or token_id == pad_token_id) 
         else token_id 
         for i, token_id in enumerate(tokens[1:])]
    )
    code_mask.extend(
        [True if (i >= answer_start and token_id != pad_token_id)
         else False 
         for i, token_id in enumerate(tokens[1:])]
    )
    
    return labels, code_mask

def tokenize_code(text,tokenizer,max_length):
    tokens = tokenizer.encode(
        text,
        add_special_tokens=False,
        truncation=True,
        max_length=max_length-2 
    )
    
    tokens = [tokenizer.bos_token_id] + tokens + [tokenizer.eos_token_id]
    padding_length = max_length - len(tokens)
    if padding_length > 0:
        tokens.extend([tokenizer.pad_token_id] * padding_length)
        attention_mask = [1] * (len(tokens) - padding_length) + [0] * padding_length
    else:
        attention_mask = [1] * len(tokens)
        
    return tokens, attention_mask

def filter_line_diff(line_diff, input_str, input_type):
    flag = '```'
    res = []
    input_lines = input_str.split('\n')
    code_blocks = []
    
    start = -1
    for i, line in enumerate(input_lines):
        if flag in line:
            if start == -1:
                start = i + 1 
            else:
                end = i - 1 
                if start <= end:
                    code_blocks.append((start, end))
                start = -1
    
    if not code_blocks:
        return line_diff
    
    for diff in line_diff:
        if input_type == 'bad' and diff['diff_type'] == 'removed':
            line_number = diff['line_number_bad']
        elif input_type == 'good' and diff['diff_type'] == 'added':
            line_number = diff['line_number_good']
        else:
            continue
        
        for (block_start, block_end) in code_blocks:
            if block_start <= line_number <= block_end:
                res.append(diff)
                break 
    
    return res

def filter_token_diff(token_diff, input_str, input_type):
    flag = '```'
    res = []
    code_blocks = []
    pos = 0
    
    while True:
        start = input_str.find(flag, pos)
        if start == -1:
            break
        end_flag = input_str.find(flag, start + 3)  
        if end_flag == -1:
            break
        content_start = start + 3  
        content_end = end_flag - 1  
        if content_start <= content_end:
            code_blocks.append((content_start, content_end))
        pos = end_flag + 3
    
    if not code_blocks:
        return token_diff
    
    for diff in token_diff:
        if input_type == 'bad':
            token_pos = diff.get('bad_start_index')
        elif input_type == 'good':
            token_pos = diff.get('good_start_index')
        else:
            continue
        
        if token_pos is None:
            continue
        
        for (block_start, block_end) in code_blocks:
            if block_start <= token_pos <= block_end:
                res.append(diff)
                break
    
    return res

def process_example(example,tokenizer: PreTrainedTokenizer,max_length: int,**kargs) -> Dict:
        example,good_type = format_example(example, 'good')

        example,_ = format_example(example, 'bad')
        example = format_refine(example)
        type_id = 1 if example['type']=='pair' else 0
        diff_level = kargs.get('diff_level','line')
        hybrid = kargs.get('hybrid',False)
        
        max_length = max_length

        good_token_id,good_token_mask = tokenize_code(example['good_text'],tokenizer,max_length)

        bad_token_id,bad_token_mask = tokenize_code(example['bad_text'],tokenizer,max_length)

        refine_token_id,refine_token_mask = tokenize_code(example['refind_text'],tokenizer,max_length)
        def find_answer_start(flag):
            if flag == 'fwd' or flag == 'bwd':
                flag_tokens = tokenizer(example['question'],add_special_tokens=False)
                flag_length = len(flag_tokens['input_ids'])+1
                return flag_length
            flag_text = Prompt.format(instruction=example[flag],response='')
            flag_tokens = tokenizer(flag_text,add_special_tokens=False)
            flag_length = len(flag_tokens['input_ids'])+1
            return flag_length

        if good_type==0:
            good_answer_start = find_answer_start('question')
        elif good_type==1:
            good_answer_start = find_answer_start('fwd')
        elif good_type==2:
            good_answer_start = find_answer_start('bwd')
        refine_answer_start = find_answer_start('bad_description') 
        bad_answer_start = find_answer_start('question')

        
        def create_labels(input_ids, answer_start, attention_mask):

            labels = [
                -100 if mask == 0 or i < answer_start 
                else token_id
                for i, (token_id, mask) in enumerate(zip(input_ids, attention_mask))
            ]

            return labels
        
        good_line_diff_mask = [0] * len(good_token_id)
        bad_line_diff_mask = [0] * len(bad_token_id)

        good_token_diff_mask = [0] * len(good_token_id)
        bad_token_diff_mask = [0] * len(bad_token_id)


        if example['type'] == 'pair':
            if diff_level == 'line' or hybrid:
                line_diff_info = example['line_diff_info']

                good_code = example['good']
                bad_code = example['bad']


                good_line_mapping = get_line_to_tokens_mapping(good_code, tokenizer)
                bad_line_mapping = get_line_to_tokens_mapping(bad_code, tokenizer)
                
                for diff in line_diff_info:
                    if diff['diff_type'] == 'removed': 
                        assert diff['line_number_bad'] is not None
                        line_info = bad_line_mapping.get(diff['line_number_bad'])
                        if line_info:
                            content = line_info['content'].strip()
                            diff_content = diff['content']        
                            assert content == diff_content
                            for i in range(line_info['start'], line_info['end']):
                                if i < len(bad_line_diff_mask):
                                    bad_line_diff_mask[i] = 1
                                    
                    elif diff['diff_type'] == 'added': 
                        assert diff['line_number_good'] is not None
                        line_info = good_line_mapping.get(diff['line_number_good'])
                        if line_info:
                            content = line_info['content'].strip()
                            diff_content = diff['content']

                            assert content == diff_content
                            for i in range(line_info['start'], line_info['end']):
                                if i < len(good_line_diff_mask):
                                    good_line_diff_mask[i] = 1
    
                
            if diff_level == 'token' or hybrid:
                token_diff_info = example['token_diff_info']
                
                good_code = example['good']
                bad_code = example['bad']

                good_char_to_token, good_tokens = create_char_to_token_mapping(good_code, tokenizer)
                bad_char_to_token, bad_tokens = create_char_to_token_mapping(bad_code, tokenizer)
                
                good_stripped_index = adjust_char_index(good_code)
                bad_stripped_index = adjust_char_index(bad_code)
                

                for diff in token_diff_info:
                    if diff['diff_type'] == 'delete':  
                        start_char = bad_stripped_index.get(diff['bad_start_index'])
                        end_char = bad_stripped_index.get(diff['bad_end_index'])

                        start_token_idx = bad_char_to_token.get(start_char)
                        end_token_idx = bad_char_to_token.get(end_char-1) 
                        
                        for idx in range(start_token_idx, end_token_idx + 1):
                            if idx < len(bad_token_diff_mask):
                                bad_token_diff_mask[idx] = 1
                    elif diff['diff_type'] == 'insert': 
                        start_char = good_stripped_index.get(diff['good_start_index'])
                        end_char = good_stripped_index.get(diff['good_end_index'])

                        
                        start_token_idx = good_char_to_token.get(start_char)
                        end_token_idx = good_char_to_token.get(end_char - 1) 

                        for idx in range(start_token_idx, end_token_idx + 1):
                            if idx < len(good_token_diff_mask):
                                good_token_diff_mask[idx] = 1
                    elif diff['diff_type'] == 'replace':
                        good_start_char_idx = good_stripped_index.get(diff['good_start_index'])
                        bad_start_char_idx = bad_stripped_index.get(diff['bad_start_index'])
                        good_end_char_idx = good_stripped_index.get(diff['good_end_index'] )
                        bad_end_char_idx = bad_stripped_index.get(diff['bad_end_index'] )

                        if None in [good_start_char_idx, good_end_char_idx]:
                            print('good_start_char_idx:',good_start_char_idx)
                            print("good_end_char_idx:", good_end_char_idx)
                            print("good_char_to_token:",good_char_to_token)
                        good_start_token_idx = good_char_to_token.get(good_start_char_idx)

                        good_end_token_idx = good_char_to_token.get(good_end_char_idx - 1)
                        
                        bad_start_token_idx = bad_char_to_token.get(bad_start_char_idx)
                        bad_end_token_idx = bad_char_to_token.get(bad_end_char_idx - 1)
                        
                        
                        for idx in range(good_start_token_idx, good_end_token_idx + 1):
                            if idx < len(good_token_diff_mask):
                                good_token_diff_mask[idx] = 1
                        for idx in range(bad_start_token_idx, bad_end_token_idx + 1):
                            if idx < len(bad_token_diff_mask):
                                bad_token_diff_mask[idx] = 1
        
        good_labels = create_labels(good_token_id, good_answer_start, good_token_mask)
        bad_labels = create_labels(bad_token_id, bad_answer_start, bad_token_mask)
        refine_labels = create_labels(refine_token_id, refine_answer_start, refine_token_mask)
        
        
        if diff_level == 'line' or hybrid:
            good_line_diff_mask = adjust_mask_for_full_sequence(
                good_line_diff_mask, good_answer_start, max_length
            )
            bad_line_diff_mask = adjust_mask_for_full_sequence(
                bad_line_diff_mask, bad_answer_start, max_length
            )

        if diff_level == 'token' or hybrid:
            good_token_diff_mask = adjust_mask_for_full_sequence(
                good_token_diff_mask, good_answer_start, max_length
            )
            bad_token_diff_mask = adjust_mask_for_full_sequence(
                bad_token_diff_mask, bad_answer_start, max_length
            )
           
        
        item = {
            'correct_input_ids': good_token_id,
            'wrong_input_ids': bad_token_id,
            'refine_input_ids': refine_token_id,
            'correct_labels': good_labels,
            'wrong_labels': bad_labels,
            'refine_labels': refine_labels,
            'good_line_diff_mask': good_line_diff_mask,
            'bad_line_diff_mask': bad_line_diff_mask,
            'good_token_diff_mask': good_token_diff_mask,
            'bad_token_diff_mask': bad_token_diff_mask,
            'correct_attention_mask': good_token_mask,
            'wrong_attention_mask': bad_token_mask,
            'refine_attention_mask': refine_token_mask,
            'type_ids': type_id
        }
        example = {k: v for k, v in item.items()}

        return example
    

def prepare_dataset(
    problems: HFDataset,
    tokenizer: PreTrainedTokenizer,
    max_length: int = 2048,
    diff_level: str = 'line',
    hybrid: bool = False,
    line_weight: int = 1,
    token_weight: int = 1
) -> Dataset:
    global Prompt
    model_name = tokenizer.name_or_path.lower()
    if 'magic' in model_name:
        Prompt = Prompt_1
    elif 'sem' in model_name:
        Prompt = Prompt_2
    else:
        Prompt = Prompt_2
    print('Selected Prompt:\n'+Prompt)
    if 'bad_description' not in problems.column_names:
        problems = problems.add_column('bad_description',['']*len(problems))
    dataset = problems.map(lambda x: process_example(x, tokenizer, max_length,diff_level=diff_level,hybrid=hybrid,line_weight=line_weight,token_weight=token_weight),desc="Processing examples",num_proc=32,remove_columns=problems.column_names,
                           )
    return dataset


def fugai(item):
    item['question'] = item['formated_question'] if item['formated_question']!='' else item['question']
    return item

def get_line_to_tokens_mapping(code: str, tokenizer: PreTrainedTokenizer) -> dict:
    lines = code.split('\n')
    current_token_idx = 0
    line_to_tokens = {}
    
    for line_idx, line in enumerate(lines):
        line_tokens = tokenizer.encode(line+'\n', add_special_tokens=False)
        line_token_count = len(line_tokens)
        
        line_to_tokens[line_idx] = {
            'start': current_token_idx,
            'end': current_token_idx + line_token_count,
            'content': line
        }
        current_token_idx += line_token_count
        
    return line_to_tokens


def adjust_mask_for_full_sequence(diff_mask, answer_start, max_length):
    full_mask = [0] * answer_start + diff_mask

    if len(full_mask) > max_length:
        full_mask = full_mask[:max_length]
    else:
        full_mask.extend([0] * (max_length - len(full_mask)))
    return full_mask


def print_tokens_with_mask(tokens, mask, tokenizer):
    decoded_tokens = tokenizer.convert_ids_to_tokens(tokens)
    for token, mask_value in zip(decoded_tokens, mask):
        if mask_value == 1:
            print(f"{token}: {mask_value}")




def create_char_to_token_mapping(text: str, tokenizer: PreTrainedTokenizer):
    if not text:
        return {}, []
    
    encoding = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)
    offset_mapping = encoding['offset_mapping']
    if not offset_mapping:
        return {}, []
    
    char_to_token = {}
    current_token = 0
    max_char = len(text)
    
    for char_idx in range(max_char):
        while current_token < len(offset_mapping):
            start, end = offset_mapping[current_token]
            if start <= char_idx < end:
                char_to_token[char_idx] = current_token
                break
            current_token += 1
        else:
            char_to_token[char_idx] = len(offset_mapping) - 1
    
    return char_to_token, encoding['input_ids']



def adjust_char_index(code: str) -> int:
        lines = code.split('\n')
        stripped_to_original = {}
        stripped_pos = 0
        original_pos = 0
        stripped_to_original[stripped_pos] = original_pos
        for i, line in enumerate(lines):
            stripped_line = line.lstrip()
            if len(stripped_line) != len(line):
                space_count = len(line) - len(stripped_line)
                original_pos += space_count
                
            for _ in stripped_line:
                stripped_to_original[stripped_pos] = original_pos
                stripped_pos += 1
                original_pos += 1
                
            if i < len(lines) - 1: 
                stripped_to_original[stripped_pos] = original_pos
                stripped_pos += 1
                original_pos += 1
            else:
                if stripped_pos in stripped_to_original:
                    stripped_to_original[stripped_pos] = original_pos
        
        stripped_to_original[stripped_pos] = original_pos
        
        return stripped_to_original

    
