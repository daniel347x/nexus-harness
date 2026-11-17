"""validate.py with the merged trigger vocabulary: group B's new act `on-toolkit-edit` (adding or changing a worker
clause, a guidance page, a clause's statuses or a role) is accepted into the vocabulary at the merge
(rubric_reconciliation.md). Same arguments and exit codes as validate.py.

usage: python3 validate_final.py FILE.jsonl [--complete FILE_NAME ...]
"""
import os, sys, runpy
sys.path.insert(0, os.path.dirname(__file__))
import s1lib
if 'on-toolkit-edit' not in s1lib.TRIGGERS:
    s1lib.TRIGGERS.append('on-toolkit-edit')
runpy.run_path(os.path.join(os.path.dirname(__file__), 'validate.py'), run_name='__main__')
