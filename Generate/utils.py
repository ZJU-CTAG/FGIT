import difflib
import re


def get_line_diff(bad,good):
    lines1 = bad.split('\n')
    lines2 = good.split('\n')
    lines1 = [line.strip() for line in lines1]
    lines2 = [line.strip() for line in lines2]
    differ = difflib.Differ()
    diff = list(differ.compare(lines1, lines2))
 
    diff_info = []
    line_num1 = 0
    line_num2 = 0

    for line in diff:
        if line.startswith(' '):
            line_num1 += 1
            line_num2 += 1
        elif line.startswith('-'):
            diff_info.append({
                'line_number_bad': line_num1,
                'line_number_good': None,
                'content': line[2:],
                'diff_type': 'removed',
                'level':'line'
            })
            line_num1 += 1
        elif line.startswith('+'):
            diff_info.append({
                'line_number_bad': None,
                'line_number_good': line_num2,
                'content': line[2:],
                'diff_type': 'added',
                'level':'line'
            })
            line_num2 += 1

    return diff_info

def get_token_diff(bad,good):
    lines1 = bad.split('\n')
    lines2 = good.split('\n')
    lines1 = [line.lstrip() for line in lines1]
    lines2 = [line.lstrip() for line in lines2]
    bad = '\n'.join(lines1)
    good = '\n'.join(lines2)
    matcher = difflib.SequenceMatcher(None, bad, good)
    diff_info = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            continue
        elif tag == 'replace':
            diff_info.append({
                'bad_start_index': i1,
                'bad_end_index': i2,
                'good_start_index': j1,
                'good_end_index': j2,
                'before_content': bad[i1:i2],
                'after_content': good[j1:j2],
                'diff_type': 'replace',
                'level':'token'
            })
        elif tag == 'delete':
            diff_info.append({
                'bad_start_index': i1,
                'bad_end_index': i2,
                'good_start_index': None,
                'good_end_index': None,
                'before_content': bad[i1:i2],
                'diff_type': 'delete',
                'level':'token'
            })
        elif tag == 'insert':
            diff_info.append({
                'bad_start_index': None,
                'bad_end_index': None,
                'good_start_index': j1,
                'good_end_index': j2,
                'after_content': good[j1:j2],
                'diff_type': 'insert',
                'level':'token'
            })
    return diff_info
