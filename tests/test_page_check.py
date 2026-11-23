import hashlib
import json
import math
import stat
import sys
from pathlib import Path

import pytest

pdfium = pytest.importorskip('pypdfium2')
Image = pytest.importorskip('PIL.Image')

from local_vector_batch.cli import main
from local_vector_batch.page_check import normalize, parse_answers, judge, run_check


RUNNER = r'''#!{python}
import hashlib, json, os, sys
from pathlib import Path
args = sys.argv[1:]
store = Path(args[args.index('--store') + 1])
batch = json.loads(Path(args[args.index('--request') + 1]).read_text())
log = Path(os.environ['STAND_IN_LOG'])
with log.open('a') as handle:
    handle.write(json.dumps(dict(args=args, batch=batch)) + '\n')
mode = os.environ.get('STAND_IN_MODE', '')
if mode == 'busy':
    print(json.dumps(dict(status='busy', error='Device lease is held')))
    sys.exit(2)
answers = json.loads(os.environ['STAND_IN_ANSWERS'])
results = []
store.mkdir(parents=True, exist_ok=True)
for request in batch['requests']:
    receipt = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    (store / (receipt + '.json')).write_text('{}')
    complete = mode != 'incomplete'
    results.append(dict(status='completed' if complete else 'incomplete', complete=complete,
                        text=json.dumps(dict(answers=answers)), model='stand-in', revision='r1',
                        receipt_id=receipt, session_id='s1', domain_acceptance='unverified'))
print(json.dumps(dict(status='completed' if mode != 'incomplete' else 'incomplete', results=results)))
sys.exit(3 if mode == 'incomplete' else 0)
'''


def make_pdf(path, pages=2):
    images = [Image.new('RGB', (200, 300), 'white') for _ in range(pages)]
    images[0].save(path, 'PDF', resolution=72, save_all=True, append_images=images[1:])
    return path


@pytest.fixture
def job(tmp_path, monkeypatch):
    runner = tmp_path / 'askmill'
    runner.write_text(RUNNER.replace('{python}', sys.executable))
    runner.chmod(runner.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / 'calls.jsonl'
    monkeypatch.setenv('STAND_IN_LOG', str(log))
    monkeypatch.setenv('STAND_IN_ANSWERS', json.dumps([
        dict(n=1, source='printed', answer='उ0 प्र0', quote='राज्य उ0 प्र0'),
        dict(n=2, source='printed', answer='999', quote='Total 999'),
    ]))
    pdf = make_pdf(tmp_path / 'a.pdf')
    items = tmp_path / 'items.jsonl'
    rows = [dict(id='a', pdf=str(pdf), page=1, field='state', value='उ०  प्र०'),
            dict(id='b', pdf=str(pdf), page=1, question='What is the total?', value='998')]
    items.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
    return dict(runner=runner, log=log, pdf=pdf, items=items, output=tmp_path / 'out')


def calls(job):
    return [json.loads(l) for l in job['log'].read_text().splitlines()] if job['log'].exists() else []


def results(job):
    return {r['id']: r for r in map(json.loads, (job['output'] / 'results.jsonl').read_text().splitlines())}


def check(job):
    return run_check(job['items'], job['output'], askmill=job['runner'])


def test_normalize_whitespace_and_hindi_abbreviation_zero_only():
    assert normalize('  उ0  प्र0 ') == normalize('उ० प्र०')
    assert normalize('क्र0सं0') == normalize('क्र०सं०')
    assert normalize('10') != normalize('१०')
    assert normalize('ख05') != normalize('ख०5')
    assert normalize('100') == '100'
    assert normalize('1, 436') != normalize('1,436')


@pytest.mark.parametrize('answer,value,verdict', [
    (dict(source='printed', answer='Rs. 12,34,567', quote='x'), 'Rs.  12,34,567', 'agreed'),
    (dict(source='printed', answer='12,34,568', quote=''), '12,34,567', 'disagreed'),
    (dict(source='printed', answer='abc', quote=''), 'ABC', 'disagreed'),
    (dict(source='handwriting', answer='12', quote='12'), '12', 'unreadable'),
    (dict(source='seal', answer='12', quote='12'), '12', 'unreadable'),
    (dict(source='logo', answer='12', quote=''), '12', 'unreadable'),
    (dict(source='signature', answer='12', quote=''), '12', 'unreadable'),
    (dict(source='printed', answer='  ', quote=''), '12', 'unreadable'),
    (None, '12', 'unreadable'),
])
def test_only_exact_printed_answer_agrees(answer, value, verdict):
    assert judge(value, answer)['verdict'] == verdict


def test_parse_rejects_malformed_and_conflicting_answers():
    assert parse_answers('not json', 2) == {}
    text = json.dumps(dict(answers=[dict(n=1, source='printed', answer='a', quote=''),
                                    dict(n=1, source='printed', answer='b', quote=''),
                                    dict(n=2, source='printed', answer='c', quote=''),
                                    dict(n=3, source='printed', answer='d', quote='')]))
    assert set(parse_answers(text, 2)) == {2}


def test_one_full_page_300dpi_request_with_all_questions_and_blind_values(job):
    before = job['pdf'].read_bytes()
    summary = check(job)
    assert summary['status'] == 'complete' and summary['counts'] == dict(agreed=1, disagreed=1, unreadable=0)
    sent = calls(job)
    assert len(sent) == 1 and len(sent[0]['batch']['requests']) == 1
    request = sent[0]['batch']['requests'][0]
    assert sent[0]['args'][sent[0]['args'].index('--profile') + 1] == 'vision-review'
    assert '--lease' not in sent[0]['args']
    assert 'state' in request['prompt'] and 'What is the total?' in request['prompt']
    assert '998' not in request['prompt'] and 'प्र०' not in request['prompt']
    assert len(request['images']) == 1
    with Image.open(request['images'][0]) as image:
        assert image.size == (math.ceil(200 * 300 / 72), math.ceil(300 * 300 / 72))
    got = results(job)
    assert got['a']['verdict'] == 'agreed' and got['a']['stays_flagged'] is False
    assert got['b']['verdict'] == 'disagreed' and got['b']['stays_flagged'] is True
    assert got['b']['current_value'] == '998' and got['b']['answer'] == '999' and got['b']['quote'] == 'Total 999'
    assert got['a']['receipt_id'] and got['a']['dpi'] == 300 and got['a']['value_changed'] is False
    assert got['a']['source_reported'] == 'printed' and got['a']['printed_source_verified'] is False
    assert job['pdf'].read_bytes() == before
    assert list((job['output'] / 'receipts').glob('*/stdout.json'))


def test_resume_by_item_sends_only_new_items(job):
    check(job)
    rows = job['items'].read_text()
    extra = dict(id='c', pdf=str(job['pdf']), page=2, field='date', value='01 Jul 2026')
    job['items'].write_text(rows + json.dumps(extra) + '\n')
    summary = check(job)
    sent = calls(job)
    assert len(sent) == 2 and 'date' in sent[1]['batch']['requests'][0]['prompt']
    assert 'state' not in sent[1]['batch']['requests'][0]['prompt']
    assert summary['already_done'] == 2 and len(results(job)) == 3
    check(job)
    assert len(calls(job)) == 2


def test_torn_last_result_line_is_rerun(job):
    check(job)
    path = job['output'] / 'results.jsonl'
    lines = path.read_text().splitlines(True)
    path.write_text(lines[0] + lines[1][:20])
    check(job)
    assert len(calls(job)) == 2 and set(results(job)) == {'a', 'b'}


def test_busy_lease_stops_without_recording_results(job, monkeypatch):
    monkeypatch.setenv('STAND_IN_MODE', 'busy')
    summary = check(job)
    assert summary['status'] == 'stopped' and summary['runner_status'] == 'busy' and summary['pending'] == 2
    assert not (job['output'] / 'results.jsonl').exists() or not results(job)
    monkeypatch.delenv('STAND_IN_MODE')
    assert check(job)['status'] == 'complete'


def test_incomplete_response_stays_flagged_as_unreadable(job, monkeypatch):
    monkeypatch.setenv('STAND_IN_MODE', 'incomplete')
    summary = check(job)
    assert summary['counts']['unreadable'] == 2 and summary['counts']['agreed'] == 0
    assert all(r['stays_flagged'] for r in results(job).values())


def test_changed_pdf_is_refused_after_results(job):
    check(job)
    job['pdf'].write_bytes(make_pdf(job['pdf'].with_name('b.pdf'), pages=3).read_bytes())
    summary = check(job)
    assert summary['already_done'] == 0 and len(calls(job)) == 2


@pytest.mark.parametrize('row,message', [
    (dict(page=1, field='x', question='y', value='1'), 'exactly one'),
    (dict(page=1, field='x', value='  '), 'value'),
    (dict(page=0, field='x', value='1'), 'page'),
    (dict(page=9, field='x', value='1'), 'outside'),
])
def test_bad_items_are_refused_before_any_model_call(job, row, message):
    job['items'].write_text(json.dumps(dict(pdf=str(job['pdf']), **row)) + '\n')
    with pytest.raises(ValueError, match=message):
        check(job)
    assert calls(job) == []


def test_cli_command(job, capsys):
    code = main(['page-check', '--input', str(job['items']), '--output', str(job['output']),
                 '--askmill', str(job['runner']), '--json'])
    assert code == 0 and json.loads(capsys.readouterr().out)['counts']['agreed'] == 1
