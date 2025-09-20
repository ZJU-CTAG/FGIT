import os
import re
import select
from typing import Sequence
from datasets import load_dataset,load_from_disk,concatenate_datasets,Dataset
import json
from tqdm import tqdm
from transformers import AutoTokenizer
from utils import get_line_diff,get_token_diff
import random
from multiprocessing import Pool
import itertools

os.environ["HF_DATASETS_CACHE"] = "NO_CACHE"

def tokenize_data(example,tokenizer):
    good_tokens =  tokenizer(example['code'])
    bad_tokens = tokenizer(example['wrong_sim'])
    question_tokens = tokenizer(example['problem'])
    good_len = len(good_tokens['input_ids'])+len(question_tokens['input_ids'])
    bad_len = len(bad_tokens['input_ids'])+len(question_tokens['input_ids'])
    example['token_len'] = good_len if good_len > bad_len else bad_len
    return example

def read_commit_data(root_path,tokenizer):
    dataset = load_from_disk(root_path)
    dataset = dataset['train']
    dataset = dataset.map(lambda x: tokenize_data(x,tokenizer),num_proc=32)
    dataset = dataset.filter(lambda x: len(x['tokens']) < 2048)
    selected_dataset = sorted_dataset.select(range(5000))
    selected_dataset = selected_dataset.add_column('type',['general']*len(selected_dataset))
    return selected_dataset




def read_problem_data(root_path,tokenizer):
    dataset = load_dataset('json',data_files=os.path.join(root_path,'dataset_*.jsonl'),split='train')
    print(len(dataset))
    dataset = dataset.map(lambda x: tokenize_data(x,tokenizer),num_proc=32)
    dataset = dataset.filter(lambda x: x['token_len'] < 2048)
    dataset = dataset.map(lambda x: {'similarity_ratio': x['similarity']/(len(x['code'].strip())+len(x['wrong_sim'].strip()))},num_proc=32)
    dataset = dataset.filter(lambda x: x['similarity_ratio']<=0.15 and x['similarity']>=0.02)
    selected_dataset = dataset.shuffle(seed=42)
    def format(item):
        item['code'] = re.sub(r'\n+', '\n', item['code'])
        item['code'] = "```python\n"+item['code']+"\n```"
        item['wrong_sim'] = re.sub(r'\n+', '\n', item['wrong_sim'])
        item['wrong_sim'] = "```python\n"+item['wrong_sim']+"\n```"
        return item
    selected_dataset = selected_dataset.map(format,num_proc=32)
    selected_dataset = selected_dataset.add_column('type',['pair']*len(selected_dataset))
    selected_dataset = selected_dataset.map(lambda x: {'line_diff_info': get_line_diff(x['wrong_sim'],x['code'])},num_proc=32)
    selected_dataset = selected_dataset.map(lambda x: {'token_diff_info': get_token_diff(x['wrong_sim'],x['code'])},num_proc=32)

    selected_dataset = selected_dataset.remove_columns(['submission_id','problem_id','user_id','cpu_time','memory','status','language','wrong_status','wrong_lang'])
    selected_dataset = selected_dataset.rename_column('wrong_sim','bad')
    selected_dataset = selected_dataset.rename_column('code','good')
    selected_dataset = selected_dataset.rename_column('problem','question')
    return selected_dataset


def repropocess_diff_data(root_path,tokenizer):
    dataset = load_dataset('json',data_files=root_path,split='train')
    print(len(dataset))
    def reformat(item):
        item['good'] = re.sub(r'\n+', '\n', item['good'])
        item['good'] = item['good'].replace('```python\n','').replace('\n```','').strip()
        item['bad'] = re.sub(r'\n+', '\n', item['bad'])
        item['bad'] = item['bad'].replace('```python\n','').replace('\n```','').strip()
        return item

    selected_dataset = dataset.map(reformat,num_proc=32)
    selected_dataset = selected_dataset.map(lambda x: {'line_diff_info': get_line_diff(x['bad'],x['good'])},num_proc=32)
    selected_dataset = selected_dataset.map(lambda x: {'token_diff_info': get_token_diff(x['bad'],x['good'])},num_proc=32)
    return selected_dataset





def tokenize_sft_data(example,tokenizer):
    ins_tokens = tokenizer(example['instruction'])
    res_tokens = tokenizer(example['response'])
    example['token_len'] = len(ins_tokens['input_ids'])+len(res_tokens['input_ids'])
    return example

def adapt_dataset(dataset, reference_dataset):
    features = reference_dataset.features
    
    for feature_name in features:
        if feature_name not in dataset.features:
            if isinstance(features[feature_name], Sequence):
                dataset = dataset.map(lambda x: {feature_name: []})
            else:
                dataset = dataset.map(lambda x: {feature_name: None})

    return dataset.cast(features)


def read_sft_data(data_path,tokenizer):
    dataset = load_from_disk(data_path)
    return dataset

def process_score(item,prefix):
    if prefix == 'good':
        flag1 = 'eval_result'
        flag2 = 'score'
    elif prefix == 'bad':
        flag1 = 'bad_eval_result'
        flag2 = 'bad_score'
    lines = item[flag1]
    pattern = r'([1-5])'
    flag = False
    for line in lines.split('\n'):
        if 'score' in line:
            flag = True
            score = line.split(':')[-1]
            match = re.search(pattern,score)
            if match:
                score = match.group(1)
                item[flag2] = float(score)
            else:
                item[flag2] = 0
    return item

def read_pyx_data(data_path,tokenizer):
    dataset = load_dataset('json',data_files=data_path,split='train')
    dataset = dataset.shuffle(seed=42)
    dataset = dataset.map(format_pyx,num_proc=32)
    
    dataset = dataset.rename_column('response','good')
    dataset = dataset.add_column('bad',['']*len(dataset))
    dataset = dataset.add_column('similarity',[0]*len(dataset))
    dataset = dataset.add_column('type',['general']*len(dataset))
    dataset = dataset.remove_columns(['fwd_mnl','bwd_mnl','id','nl'])
    return dataset

FWD_PROMPT="""Simulate the Execution: You are given a Python function and an assertion containing a function input. Complete the assertion containing the execution output corresponding to the given input in [ANSWER] and [/ANSWER] tags.
{prompt}
"""
BWD_PROMPT="""Deduce the Semantic Constraints: You are given a Python program and its expected output. Find one input such that executing the program with the input leads to the given output. Complete the assertion with one such input in between [ANSWER] and [/ANSWER].
{prompt}
"""

def format_pyx(item):
    if item['nl']!='':
        item['question'] = item['nl']
    elif item['fwd_mnl']!='':
        item['question'] = FWD_PROMPT.format(prompt=item['fwd_mnl'])
    elif item['bwd_mnl']!='':
        item['question'] = BWD_PROMPT.format(prompt=item['bwd_mnl'])

    return item

def good_bad_format(item:str):
    flag = '```'
    if flag in item:
        lindex = item.find(flag)
        rindex = item.rfind(flag)
        if lindex == rindex:
            item = item[item.find(flag):]
            return item
        else:
            item = item[item.find(flag):item.rfind(flag)+len(flag)]
            return item

    return item

def find_common_prefix_for_good(a_lines,b_str):
        for i,line in enumerate(a_lines):
            if b_str.lower() == line.lower():
                return i
        return -1


def process_item(item):
    item['type'] = 'pair'
    item['good'] = re.sub(r'\n+', '\n', item['good']).strip()
    original_good = item['good']
    new_items = []
    for bad in item['bad']:
        cleaned_bad = re.sub(r'\n+', '\n', bad).strip()
        new_items.append({
            'type': 'pair',
            'good': item['good'],
            'bad': cleaned_bad,
            'question': item['question'],
            'original_good': original_good,
            'original_bad':cleaned_bad
        })
    return new_items

def reprocess_evalapalaca_data(root_path):
    dataset = load_from_disk(root_path)
    print(len(dataset))
    dataset =dataset.rename_columns({'instruction':'question','response':'good'}) 
    dataset = dataset.to_list()
    
    with Pool(processes=1) as pool:
        results = list(tqdm(pool.imap(process_item, dataset), total=len(dataset)))
    
    all_new_items = list(itertools.chain.from_iterable(results))

    selected_dataset = Dataset.from_list(all_new_items)
    selected_dataset = selected_dataset.map(lambda x: {'line_diff_info': get_line_diff(x['bad'],x['good'])} if x['type']=='pair' else {'line_diff_info':None},num_proc=32)
    selected_dataset = selected_dataset.map(lambda x: {'token_diff_info': get_token_diff(x['bad'],x['good'])} if x['type']=='pair' else {'token_diff_info':None},num_proc=32)
    root_path = root_path+'diff'
    selected_dataset.save_to_disk(root_path)


