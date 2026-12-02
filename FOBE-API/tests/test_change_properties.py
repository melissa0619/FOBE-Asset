import pytest
from mapping_change_detection import compare_sources
from unmapped_change_store import UnmappedChangeStore
from storage.change_properties import differences

@pytest.mark.parametrize('field', ['ifc_name','ifc_type','ifc_description','ifc_object_type','ifc_tag','ifc_classification'])
def test_ifc_properties_mapped_and_unmapped(field, tmp_path):
    before={'ifc_global_id':'g', field:'old'}; after={**before, field:'new'}
    result=compare_sources({'ifc':before,'itemit':{}},{'ifc':after,'itemit':{}},{'ifc':True,'itemit':True})
    assert [x['field'] for x in result['changes']] == [field]
    store=UnmappedChangeStore(tmp_path/'monitor.db',tmp_path/'unused.db')
    assert store.process_ifc({'revision':'1','models':{'black':[before]}},set()) == 0
    assert store.process_ifc({'revision':'2','models':{'black':[after]}},set()) == 1
    assert store.current(set(),set())[0]['changed_fields'][field] == {'previous':'old','latest':'new'}

@pytest.mark.parametrize('field', ['name','serial','description','type','current_location','archived'])
def test_itemit_properties_mapped_and_unmapped(field,tmp_path):
    before={field:False if field=='archived' else 'old'}; after={field:True if field=='archived' else 'new'}
    result=compare_sources({'ifc':{},'itemit':before},{'ifc':{},'itemit':after},{'ifc':True,'itemit':True})
    assert [x['field'] for x in result['changes']] == [field]
    store=UnmappedChangeStore(tmp_path/'monitor.db',tmp_path/'unused.db')
    with store._connect() as conn: assert store._record(conn,category='itemit',identity='asset',previous=before,latest=after,generation='1')
    assert field in store.current(set(),set())[0]['changed_fields']

def test_excluded_fields_and_collection_normalization():
    assert not differences('ifc',{'model_key':'black','ifc_global_id':'g','ifc_name':'A'},{'model_key':'white','ifc_global_id':'h','ifc_name':'A'})
    assert not differences('itemit',{'id':'a','createdAt':'old','name':'A'},{'id':'b','createdAt':'new','name':'A'})
    a={'collection_memberships':[{'id':'1','name':'A','source':'one'},{'id':'2','name':'B'}]}; b={'collection_memberships':[{'id':'2','name':'B'},{'id':'1','name':'A','source':'two'}]}
    assert not differences('itemit',a,b)
    b['collection_memberships'][0]['name']='C'
    assert list(differences('itemit',a,b)) == ['collections']

def test_unmapped_consolidates_and_reverts_without_erasing_history(tmp_path):
    store=UnmappedChangeStore(tmp_path/'monitor.db',tmp_path/'unused.db')
    with store._connect() as conn:
        store._record(conn,category='itemit',identity='asset',previous={'name':'A'},latest={'name':'B'},generation='1')
        store._record(conn,category='itemit',identity='asset',previous={'current_location':'X'},latest={'current_location':'Y'},generation='2')
        store._record(conn,category='itemit',identity='asset',previous={'name':'B'},latest={'name':'C'},generation='3')
    assert store.current(set(),set())[0]['changed_fields']=={'name':{'previous':'A','latest':'C'},'current_location':{'previous':'X','latest':'Y'}}
    with store._connect() as conn:
        store._record(conn,category='itemit',identity='asset',previous={'name':'C'},latest={'name':'A'},generation='4')
        store._record(conn,category='itemit',identity='asset',previous={'current_location':'Y'},latest={'current_location':'X'},generation='5')
    assert store.current(set(),set()) == [] and len(store.history()) == 5

def test_completed_itemit_events_consolidate_type_and_collection_changes(tmp_path):
    import json, sqlite3
    source=tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.executescript('''CREATE TABLE change_events (id INTEGER PRIMARY KEY,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);
          CREATE TABLE sync_runs (started_at TEXT,status TEXT,process_completed_at TEXT);
          CREATE TABLE items (id TEXT,name TEXT);
          INSERT INTO sync_runs VALUES ('run','SUCCESS','done'); INSERT INTO items VALUES ('asset','Chair');''')
    store=UnmappedChangeStore(tmp_path/'monitor.db',source)
    assert store.process_itemit_events(set()) == 0
    with sqlite3.connect(source) as conn:
        conn.execute('INSERT INTO change_events VALUES (1,?,?,?,?,?,?)',('ITEM_UPDATED','asset',json.dumps({'type':'A'}),json.dumps({'type':'B'}),'t1','run'))
        conn.execute('INSERT INTO change_events VALUES (2,?,?,?,?,?,?)',('ITEM_COLLECTIONS_CHANGED','asset',json.dumps([{'id':'1','name':'Office'}]),json.dumps([{'id':'2','name':'IT'}]),'t2','run'))
    assert store.process_itemit_events(set()) == 2
    row=store.current(set(),set())[0]
    assert row['source_name']=='Chair' and row['changed_fields']=={'type':{'previous':'A','latest':'B'},'collections':{'previous':'Office','latest':'IT'}}
    assert store.process_itemit_events(set()) == 0 and len(store.history()) == 2
