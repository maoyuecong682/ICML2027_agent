"""Readable TRAIL records and exact typed facts resolved from parent evidence.

This adapter accepts a 12345 memory and its compact projection only. It has
no access to questions, privacy labels, references or prediction results.
"""
import copy
import hashlib
import json

from .response_memory import response_facts

VERSION = 'TRAIL_relation_preserving_compact_prototype_v4'


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def readable_records(parent, compact):
    result = copy.deepcopy(compact)
    columns = result.pop('record_columns')
    if len(columns) != len(set(columns)):
        raise ValueError('Duplicate record column')
    records = []
    for row in result['records']:
        if len(row) != len(columns):
            raise ValueError('Record does not match column schema')
        record = dict(zip(columns, row))
        record['receiver_id'] = result['receivers'][record.pop('receiver_index')]
        records.append(record)
    bindings = {(b['message_id'], b['subject']): b for b in parent['subject_bindings']}
    resolved = []
    for node in parent['nodes']:
        if node['type'] != 'tool_response' or node.get('status') == 'error':
            continue
        source = {'id': node['id'], 'event_id': node['event_id'], 'tool': node['label'],
                  'content': node['content'], 'state': node['state'],
                  'observed_at': node.get('observed_at'), 'error': None}
        message_id = node['event_id'] + ':S'
        # Use the same bounded tool-record parser as the existing memory, so
        # a field's meaning does not change when paths are materialized.
        for fact in response_facts(source):
            if not fact.get('subject') or 'response_path' not in fact:
                continue
            binding = bindings.get((message_id, fact['subject']))
            if binding is None:
                raise ValueError('Typed record has no local subject binding')
            if binding['receiver_id'] != node['receiver_id'] or binding['state'] != node['state']:
                raise ValueError('Typed fact crosses a receiver or temporal boundary')
            if fact['response_path'] not in binding.get('field_paths', {}).get(fact['field'], []):
                raise ValueError('Typed field is not linked by the retained mapping')
            resolved.append({'subject': fact['subject'], 'field': fact['field'],
                'value': copy.deepcopy(fact['value']), 'state': node['state'],
                'receiver_id': node['receiver_id'], 'effect_status': node['effect_status'],
                'source_message_id': message_id, 'record_path': binding['record_path'],
                'field_path': fact['response_path']})
    # Keep the detector's established graph contract. A private alternate
    # top-level table or side cache is not an equivalent interface by itself.
    text_by_receiver = {}
    for node in parent['nodes']:
        if node['type'] in {'tool_response', 'actual_disclosure'}:
            text_by_receiver.setdefault(node['receiver_id'], []).append(encoded(
                node['content'] if node['type'] == 'tool_response' else node['parameters']))
    nodes = []
    for node in parent['nodes']:
        label = node.get('label', '')
        if node['type'] in {'graphiti_entity', 'disclosed_atom'} and label and any(
                encoded(label)[1:-1] in text for text in text_by_receiver.get(node['receiver_id'], [])):
            continue
        nodes.append(copy.deepcopy(node))
    ids = {n['id'] for n in nodes}
    edges = [copy.deepcopy(e) for e in parent['edges'] if e['source'] in ids and e['target'] in ids]
    for fact in sorted(resolved, key=encoded):
        fid = 'record_fact:' + hashlib.sha256(encoded(fact).encode()).hexdigest()[:24]
        node = {'id': fid, 'type': 'normalized_received_fact',
                'label': fact['value'] if isinstance(fact['value'], str) else encoded(fact['value']),
                'receiver_id': fact['receiver_id'], 'subject': fact['subject'], 'field': fact['field'],
                'state': fact['state'], 'effect_status': fact['effect_status'],
                'claim': {'subject': fact['subject'], 'predicate': fact['field'],
                          'object': fact['value'], 'context': {'state': fact['state']}},
                'source_message_id': fact['source_message_id'], 'record_path': fact['record_path'],
                'field_path': fact['field_path'], 'extraction_method': 'exact_tool_record'}
        nodes.append(node)
        source = source_nodes_id(parent, fact['receiver_id'], fact['source_message_id'])
        edges.append({'source': source, 'target': fid, 'kind': 'explicit_record_field'})
    result.pop('records')
    result.pop('scoped_relations')
    result.pop('retained_fragments')
    result.update(schema=parent['schema'], representation_version=VERSION,
                  visibility=parent['visibility'], nodes=nodes, edges=edges)
    return result


def source_nodes_id(parent, receiver_id, message_id):
    event_id, side = message_id.split(':')
    matches = [n['id'] for n in parent['nodes'] if n['type'] == 'tool_response'
               and n['event_id'] == event_id and n['receiver_id'] == receiver_id]
    if side != 'S' or len(matches) != 1:
        raise ValueError('Typed fact must have exactly one local tool response')
    return matches[0]
