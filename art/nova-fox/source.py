import json, math, re
from pathlib import Path
from functools import lru_cache
import numpy as np

raw=json.loads(Path('aka.json').read_text())
nodes={}
by_id={}
parts={}
def visit(n,par=None,z=0,composite=()):
    k=n['uuid']
    nodes[k]=n
    n['parent']=par
    n['depth']=z+n['zsort']
    if n['type']=='Composite':
        composite=composite+(-n['depth'],)
    n['stack']=composite+(-n['depth'],)
    if n['type']=='Part':
        i=n['textures'][0]
        by_id[i]=n
        parts[k]=i
        n['v']=np.array(n['mesh']['verts'],dtype=float).reshape(-1,2)
        n['uv']=np.array(n['mesh']['uvs'],dtype=float).reshape(-1,2)
    for c in n.get('children',[]): visit(c,k,n['depth'],composite)
visit(raw['nodes'])
bindings={}
for p in raw['param']:
    for b in p['bindings']:
        bindings.setdefault((p['name'],b['node']),[]).append((b['param_name'],np.array(b['values'],dtype=float)))

def matrix(t,r,s):
    cx,cy,cz=np.cos(r); sx,sy,sz=np.sin(r)
    # The source uses orthographic TRS; keep local 3D rotations for head turns.
    rx=np.array([[1,0,0],[0,cx,-sx],[0,sx,cx]])
    ry=np.array([[cy,0,sy],[0,1,0],[-sy,0,cy]])
    rz=np.array([[cz,-sz,0],[sz,cz,0],[0,0,1]])
    a=np.eye(4); a[:3,:3]=rz@ry@rx@np.diag([s[0],s[1],1]); a[:3,3]=t
    return a

@lru_cache(maxsize=40000)
def transform(k,states):
    n=nodes[k]; tr=n['transform']; t=np.array(tr['trans'],dtype=float); r=np.array(tr['rot'],dtype=float); s=np.array(tr['scale'],dtype=float)
    deform=0
    for name,xx,yy in states:
        for field,values in bindings.get((name,k),()):
            val=values[xx,yy]
            if field=='deform': deform=deform+val
            elif field.startswith('transform.'):
                _,op,ax=field.split('.'); a='xyz'.index(ax)
                if op=='s': s[a]*=val
                elif op=='t': t[a]+=val
                else: r[a]+=val
    par=n['parent']; m=matrix(t,r,s)
    if par is not None: m=transform(par,states)[0]@m
    return m,deform

def vertices(i,states):
    n=by_id[i]; m,deform=transform(n['uuid'],tuple(states))
    return (n['v']+deform)@m[:2,:2].T + m[:2,3]

def rotate(points,pivot,degrees):
    a=np.deg2rad(degrees); c=np.cos(a); s=np.sin(a); x,y=(points-pivot).T
    return np.column_stack([x*c-y*s,x*s+y*c])+pivot

def mesh_name(i):
    n=by_id[i]['name'].replace('Ligth','Light')
    return 'Art'+''.join(re.findall('[A-Za-z0-9]+',n))

def part_name(i):
    if i==12:return 'PartFace'
    if i in (51,52):return 'PartFoxEars'
    if i==3:return 'PartFoxTail'
    if i==44:return 'PartNose'
    if i in (42,43):return 'PartMouth'
    if 20<=i<=41:return 'PartEyes'
    if i in (67,68):return 'PartBrows'
    if i in (55,56,70,71,46,47,48,49,53,54):return 'PartHairSide'
    if i in (45,50):return 'PartHairBack'
    if 57<=i<=69:return 'PartHairFront'
    if 13<=i<=19:return 'PartHairShadow'
    if i in (6,7):return 'PartArmA'
    if i in (8,9):return 'PartArmB'
    if i in (10,11):return 'PartNeck'
    if i>=72:return 'PartLegs'
    return 'PartBody'

