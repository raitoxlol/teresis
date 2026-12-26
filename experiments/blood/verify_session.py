#!/usr/bin/env python3
"""MCP sessions through the C++ teresis-agent and the Blood one.

Turns: two copies of a journal get the same calls, one through C++ only and one
through whichever program each session holds, so replies and bytes must match.
Branches, merges, checkpoints and compactions by the Store happen between calls,
programs are closed or killed and swapped, and compaction is left visible to the
open ones. Together: C++ and Blood processes write one file at the same moment.
Killed: a C++ or Blood writer is killed mid-work and every answered save must
still be there. A killed process is not a power cut.

Usage: verify_session.py [SEED SECONDS] | --plant
Needs teresis-agent, agent_reference and write_reference. Started from the
coordinator's black-box test.
"""
import json, os, random, shutil, subprocess, sys, tempfile, time, threading
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
CPP = str(HERE / 'agent_reference')
BLOOD = os.environ.get('TERESIS_BLOOD', str(HERE / 'teresis-agent'))
rng = random.Random(1)
seen = Counter()

class P:
    def __init__(s,exe,db,session,branch='main'):
        s.p=subprocess.Popen([exe,'--db',str(db),'--session',session,'--branch',branch],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        s.exe=exe
        # The journal is open once it answers. A compaction before that would go unnoticed.
        s.ask(b'{"jsonrpc":"2.0","id":0,"method":"ping"}')
    def ask(s,line):
        s.p.stdin.write(line+b'\n'); s.p.stdin.flush()
        r=s.p.stdout.readline()
        assert r,('no reply',s.exe,line,s.p.stderr.read()[:300])
        return r
    def close(s,kill=False):
        if kill: s.p.kill()
        else: s.p.stdin.close()
        code=s.p.wait(20); s.p.stdout.close(); s.p.stderr.close()
        assert kill or code==0,(s.exe,code)
def call(i,name,**a): return json.dumps({"jsonrpc":"2.0","id":i,"method":"tools/call","params":{"name":name,"arguments":a}},ensure_ascii=rng.random()<.5).encode()
WORDS='harbor lantern copper meadow signal ledger falcon winter orbit basil café 東京 naïve deploy retry cache port 8080 v2.1'.split()
def text(): return ' '.join(rng.choices(WORDS,k=rng.choice([1,3,8,40,400])))[:4000]
class Script:
    """Random but plausible calls, following receipts from the reference's replies."""
    def __init__(s,sessions): s.i=0; s.ids=[]; s.rev={x:0 for x in sessions}; s.old={}; s.todo={}; s.got={}; s.keys=['area/%d'%k for k in range(12)]+['area/3/sub','área','x y']
    def next(s,who):
        s.i+=1; i=s.i; q='q%d'%i
        t=s.todo.pop(who,None)
        if t=='sync': s.todo[who]='ack'; return call(i,'memory_sync')
        if t=='ack': return call(i,'memory_ack',request=q,version=s.rev[who])

        if isinstance(t,tuple):
            k,got=t; l=call(i,'memory_publish',request=q,receipt=s.rev[who],key=k,text=text(),inputs=s.got.get(who,[])[:rng.randint(0,3)]); s.old.setdefault(who,[]).append(l); return l
        if rng.random()<.45:
            ks=rng.sample(s.keys,rng.randint(1,4)); s.todo[who]=(ks[0],1); s.got[who]=[]
            l=call(i,rng.choice(['memory_read','memory_read','memory_work']),request=q,version=s.rev[who],keys=ks); s.old.setdefault(who,[]).append(l); return l
        r=rng.random(); v=s.rev[who]
        if rng.random()<.06: v=max(0,v+rng.choice([-1,1,5,-3]))
        ks=rng.sample(s.keys,rng.randint(1,4))
        if r<.10 and s.old.get(who): seen['retry']+=1; return rng.choice(s.old[who])
        if r<.12: return call(i,'memory_publish',request=q,receipt=v,key='k',text='token ghp_'+'a1B2'*9,inputs=[])
        if r<.14: return rng.choice([call(i,'memory_nope'),b'{bad',call(i,'memory_read',request=q,version=v,keys=[]),call(i,'memory_publish',request=q,receipt=v,key='',text='x',inputs=[])])
        if r<.24: return call(i,'memory_sync')
        if r<.32: return call(i,'memory_find',query=text()[:200])
        if r<.38: return call(i,'memory_suggest',key=rng.choice(s.keys))
        if r<.46: l=call(i,'memory_ack',request=q,version=v)
        elif r<.62: l=call(i,'memory_read',request=q,version=v,keys=ks)
        elif r<.70: l=call(i,'memory_work',request=q,version=v,keys=ks)
        else:
            inp=rng.sample(s.ids[-30:],min(len(s.ids[-30:]),rng.randint(0,3)))
            if rng.random()<.04: inp=inp+[99999]
            l=call(i,'memory_publish',request=q,receipt=v,key=rng.choice(s.keys),text=text(),inputs=inp)
        s.old.setdefault(who,[]).append(l); return l
    def learn(s,who,reply):
        d=json.loads(reply); t=d.get('result',{})
        if t.get('isError'): seen['errors']+=1; seen[t['content'][0]['text'][:60]]+=1; s.todo[who]='sync' if 'pending' in t['content'][0]['text'] else None; return
        try: b=json.loads(t['content'][0]['text'])
        except (KeyError,ValueError): return
        seen['ok']+=1
        if b.get('corrections'): seen['corrections']+=1
        if 'version' in b: s.rev[who]=max(s.rev[who],b['version'])
        elif 'receipt' in b: s.rev[who]=max(s.rev[who],b['receipt'])
        if 'records' in b: s.got[who]=[x['id'] for x in b['records'] if x and x.get('id')]
        if 'saved' in b: s.ids+=b['saved']; seen['published']+=1
def store(path,*args):
    """One command or maintenance step through the C++ Store."""
    done=subprocess.run([HERE/'write_reference',path,*args],capture_output=True,timeout=60)
    return done.returncode,done.stdout,done.stderr
def session(root):
    names=['ann','bo','cy']; a,b=root/'a.agent',root/'b.agent'; s=Script(names); on={n:'main' for n in names}
    ref={n:P(CPP,a,n) for n in names}; mix={n:P(rng.choice([CPP,BLOOD]),b,n) for n in names}
    def both(*args):
        x,y=store(a,*args),store(b,*args)
        assert x==y,('store',args,x,y)
        return x[0]==0
    def reopen(n,kill=False):
        old=mix[n].exe; mix[n].close(kill); ref[n].close()
        ref[n]=P(CPP,a,n,on[n]); mix[n]=P(CPP if old==BLOOD else BLOOD,b,n,on[n]); seen['handover']+=1
    N=rng.randint(80,260); branches=0; stale=0
    for k in range(N):
        if stale and k==stale:  # Every program has met the replaced file.
            for n in names: reopen(n)
            stale=0
        n=rng.choice(names); l=s.next(n); x=ref[n].ask(l)
        y=mix[n].ask(l)
        if x!=y: raise AssertionError(('reply',k,mix[n].exe[-15:],l[:300],x[:500],y[:500]))
        s.learn(n,x)
        if b'journal replaced' in x or b'reopen failed' in x: seen['replies after compaction']+=1
        if a.exists() and a.read_bytes()!=b.read_bytes(): raise AssertionError(('journal',k,mix[n].exe[-15:],l[:300]))
        roll=rng.random()
        if roll<.07: reopen(rng.choice(names),rng.random()<.5)
        elif roll<.10:
            branches+=1; name='side%d'%branches
            if both('fork','f%d'%branches,'','0',name,'main'):
                if rng.random()<.5:  # Merged back with a key of its own, so it cannot conflict.
                    both('write','s%d'%branches,'','0','',name,'side/%d'%branches,text(),'-')
                    if both('merge','n%d'%branches,'','0',name,'main'): seen['merges']+=1
                    continue
                n=rng.choice(names); on[n]=name; reopen(n); seen['forks']+=1
        elif roll<.12:
            sides=sorted(set(on.values())-{'main'})
            if sides:
                name=rng.choice(sides)
                if both('merge','m%d'%k,'','0',name,'main'): seen['merges']+=1
                for n in names:
                    if on[n]==name: on[n]='main'; reopen(n)
        elif roll<.135:
            if both('--checkpoint'): seen['checkpoints']+=1
        elif roll<.15 and not stale:
            if both('--compact',str(rng.choice([1,3,20,1000]))): seen['compactions']+=1; stale=k+rng.randint(1,6)
        elif roll<.17:
            if both('write','w%d'%k,'','0','',rng.choice(sorted(set(on.values()))),rng.choice(s.keys),text(),'-'): seen['store writes']+=1
        if a.exists() and a.read_bytes()!=b.read_bytes(): raise AssertionError(('journal after store',k))
    for p in [*ref.values(),*mix.values()]: p.close()
    seen['sessions']+=1
def together(root):
    """Two C++ and two Blood processes on one file at once, each on its own keys."""
    db=root/'t.agent'; P(CPP,db,'first').close(); acked={}; failed=[]
    def work(i):
        try:
            who='w%d'%i; p=P([CPP,BLOOD][i%2],db,who); rev=0; mine=acked.setdefault(who,[])
            def ask(line):
                d=json.loads(p.ask(line))['result']
                return d['content'][0]['text'],d.get('isError')
            for k in range(60):
                got,error=ask(call(1,'memory_sync'))
                assert not error,(p.exe,got)
                rev=json.loads(got)['version']
                got,error=ask(call(2,'memory_read',request=who+'r%d'%k,version=rev,keys=[who+'/%d'%(k%5)]))
                if error: seen['overtaken']+=1; continue
                rev=json.loads(got)['receipt']
                line=call(3,'memory_publish',request=who+'p%d'%k,receipt=rev,key=who+'/%d'%(k%5),text='%s value %d'%(who,k),inputs=[])
                reply=p.ask(line); d=json.loads(reply)['result']
                if d.get('isError'): seen['overtaken']+=1; continue
                mine.append((line,reply))
            p.close()
        except BaseException as e: failed.append(e)
    threads=[threading.Thread(target=work,args=(i,)) for i in range(4)]
    for t in threads: t.start()
    for t in threads: t.join()
    if failed: raise AssertionError(('together',str(failed[0])[:600]))
    kept(db,acked)
    seen['together']+=1; seen['acked together']+=sum(map(len,acked.values()))
def kept(db,acked):
    """A retry of every answered save gets the same answer, from either program."""
    size=None; order=[CPP,BLOOD]; rng.shuffle(order)
    for exe in order:
        for who,saves in acked.items():
            p=P(exe,db,who)
            for l,r in saves: assert p.ask(l)==r,('lost',exe,l[:200])
            p.close()
        now=db.read_bytes() if db.exists() else b''
        if size is not None: assert now==size,'second program changed the file'
        size=now
def killed(root):
    db=root/'k.agent'; other=P(CPP,db,'watch'); acked=[]; sent=0; rev=0
    victim=rng.choice([CPP,BLOOD]); w=P(victim,db,'w'); stop=time.time()+rng.uniform(.02,1.2)
    t=threading.Timer(stop-time.time(),w.p.kill); t.start()
    lines=[]
    try:
        while True:
            r=w.ask(call(1,'memory_read',request='r%d'%sent,version=rev,keys=['n%d'%(sent%7)])); rev=json.loads(json.loads(r)['result']['content'][0]['text'])['receipt']
            l=call(2,'memory_publish',request='p%d'%sent,receipt=rev,key='n%d'%(sent%7),text='value %d '%sent+'z'*rng.choice([5,3900]),inputs=[]); lines.append(l); sent+=1
            r=w.ask(l); d=json.loads(r)['result']; assert not d.get('isError'),r
            rev=json.loads(d['content'][0]['text'])['receipt']; acked.append((l,r))
    except (AssertionError,BrokenPipeError,ValueError) as e:
        if w.p.wait(10)!=-9: raise
    t.join(); w.p.stdout.close(); w.p.stderr.close()
    order=[CPP,BLOOD]; rng.shuffle(order)
    kept(db,{'w':acked})
    # The interrupted one can be retried and the live C++ process follows.
    p=P(rng.choice(order),db,'w')
    if len(lines)>len(acked): assert b'"isError": true' not in p.ask(lines[-1]),'retry refused'; seen['interrupted retried']+=1
    p.close(); q=P(BLOOD,db,'watch'); l=call(9,'memory_sync'); assert other.ask(l)==q.ask(l); q.close(); other.close()
    seen['killed '+('C++' if victim==CPP else 'Blood')]+=1; seen['acked before kill']+=len(acked)
def run(seed,seconds):
    global rng
    rng=random.Random(seed); end=time.time()+seconds; n=0
    base=Path(tempfile.mkdtemp(prefix='jvs'))
    kinds=[session,together,killed,session,killed]
    try:
        while n<len(kinds) or time.time()<end:
            d=base/str(n); d.mkdir()
            kinds[n%len(kinds)](d)
            shutil.rmtree(d); n+=1
    finally:
        shutil.rmtree(base,ignore_errors=True)


# A file, text in it and what replaces the first occurrence.
BUGS = {
    'accepts over a pending correction': ('check.blood', 'if changed { return "pending corrections" }', ''),
    'writer does not catch up first': ('writer.blood', 'let failed = follow_file(mut memory, true)', 'let failed = ""'),
    'reader does not catch up': ('writer.blood', 'if size == memory.log.end { return "" }', 'return ""'),
    'writes without the lock': ('writer.blood', 'lock(memory.log.fd, std.os.LOCK_EX)?\n        let failed', 'let failed'),
    'retry shows the newest records': ('writer.blood', 'entry.key.view_of(), done.revision)', 'entry.key.view_of(), memory.log.revision)'),
    'search index never rebuilt': ('writer.blood', 'extend_index(held_bytes(memory.log.mapping, memory.log.map.view_of(), memory.log.data.view_of()), memory.log.state, locale, mut memory.corpus)\n', ''),
    'replaced file not noticed': ('writer.blood', 'if std.sys.stat_nlink(st) == 0 { return', 'if false { return'),
    'answers before appending': ('write.blood', '    write_at(j.fd, marker[0..8], at + 32 + body.len())?\n', ''),
}


def plant():
    for bug,(name,old,new) in BUGS.items():
        with tempfile.TemporaryDirectory() as top:
            for source in HERE.glob('*.blood'):
                if source.is_file(): shutil.copy(source,top)
            text_=(Path(top)/name).read_text()
            assert old in text_,bug
            (Path(top)/name).write_text(text_.replace(old,new,1))
            built=subprocess.run(['blood','build','--release','inspect.main','-o','teresis-agent'],cwd=top,capture_output=True)
            assert not built.returncode,(bug,built.stdout,built.stderr)
            env=dict(os.environ,TERESIS_BLOOD=top+'/teresis-agent')
            try:
                done=subprocess.run([sys.executable,__file__,'1','30'],env=env,capture_output=True,timeout=300)
                why=done.stderr.decode(errors='replace').strip().split('\n')[-1][:100] if done.returncode else ''
            except subprocess.TimeoutExpired:
                why='timed out'
            print(f'{bug}: '+(f'caught: {why}' if why else 'NOT CAUGHT'),flush=True)


def main():
    if sys.argv[1:]==['--plant']: return plant()
    seed,seconds=map(int,sys.argv[1:] or (1,45))
    run(seed,seconds)
    assert all(seen[x] for x in ('forks','merges','compactions','checkpoints','handover','killed C++','killed Blood','corrections','acked together')),seen
    print('all agree, seed',seed,dict(sorted((k,v) for k,v in seen.items() if not k.startswith('error'))))


if __name__=='__main__':
    main()
