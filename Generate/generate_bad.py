from dis import Instruction
from tracemalloc import start
from urllib import response
from datasets import load_from_disk,load_dataset,concatenate_datasets
import scipy as sp
from vllm import SamplingParams,LLM
from transformers import AutoTokenizer
import os
from Generate.prompt import generate_bad_intput
_MAGIC_SPLITTER_ = "-[[]]-this-is-really-our-highest-priority-[[]]-"

def read_data(path):
    dataset = load_dataset('json',data_files=path,split='train')
    return dataset


def tokenize_data(example,tokenizer):
    good_tokens =  tokenizer(example['new_contents'])
    bad_tokens = tokenizer(example['old_contents'])
    good_len = len(good_tokens['input_ids'])
    bad_len = len(bad_tokens['input_ids'])
    example['token_len'] = good_len if good_len > bad_len else bad_len
    return example





def generate_bad(dataset,model_path):
    def process_commit(item):
        temp = []
        item['instruction'] = item['instruction'].strip()
        item['response'] = item['response'].strip()
        user = generate_bad_intput.format(question=item['instruction'].strip(),response=item['response'].strip()).strip()
        temp.append({'role':'user','content':user})
        temp_str = tokenizer.apply_chat_template(temp,tokenize=False,add_generation_prompt=True).split(_MAGIC_SPLITTER_)[0]
        item['prompt'] = temp_str
        return item
                                                 
        
    tp_size = 8 
    tokenizer = AutoTokenizer.from_pretrained(model_path)
    sampling_params = SamplingParams(n=5,temperature=1.0,top_p=0.95,stop=tokenizer.eos_token,max_tokens=1024) 
    dataset = dataset.map(process_commit,num_proc=32)

    
    llm = LLM(model=model_path, trust_remote_code=True, gpu_memory_utilization=0.95, enforce_eager=True,tensor_parallel_size=tp_size)
    prompts = dataset['prompt']
    outputs = llm.generate(prompts, sampling_params=sampling_params)
    generated_texts = [
        [choice.text for choice in output.outputs] 
        for output in outputs
    ]
    dataset = dataset.add_column('bad',generated_texts)
    return dataset


    

if __name__ == '__main__':

    path = ''
    dataset = load_dataset('json',data_files=path,split='train')
    model_path = ''  #
    dataset = generate_bad(dataset,model_path=model_path)
    dataset.save_to_disk('')