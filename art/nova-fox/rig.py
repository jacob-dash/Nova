from source import *
import sys, itertools
from collections import defaultdict
from PIL import Image
sys.path.insert(0,'builddeps')
from moc3 import Moc3
from moc3._core import SECTION_LAYOUT,CanvasInfo
from revision import style, rest
from hair_v2 import volume
from clothes_fit import fit
from gold import arm_pose, arm_uv, arm_tris, tuft_uv, tuft_tris

out=Path('export'); placement=json.loads(Path('atlas.json').read_text())
m=Moc3(); m.header.version=3
W,H=3300,5350
center=np.array([-90.,-105.]);m.canvas=CanvasInfo(W,W/2,H/2,W,H,0)
sec=defaultdict(list)
def add(group,**cols):
    for k,v in cols.items(): sec[group+'.'+k].append(v)
def pos(xy):
    k=len(sec['keyform_position.xys']); sec['keyform_position.xys'].extend(xy.ravel());return k
params={}
def param(name,keys,default=0):
    j=len(params);params[name]=tuple(keys)
    add('parameter',ids='Param'+name,min_values=min(keys),max_values=max(keys),default_values=default,repeats=False,decimal_places=2,keyform_binding_begin_indices=j,keyform_binding_counts=1)
    add('keyform_binding',keys_begin_indices=len(sec['keys.values']),keys_counts=len(keys))
    sec['keys.values'].extend(keys)
three=(-1,0,1)
for v in ['AngleX','AngleY','AngleZ']:param(v,(-30,0,30))
for v in ['BodyAngleX','BodyAngleY','BodyAngleZ']:param(v,(-15,0,15))
for s in 'LR':
    param('Eye'+s+'Open',(0,.25,.5,.75,1),1);param('Eye'+s+'Smile',(0,1))
    for v in ['Y','Angle','Form']:param('Brow'+s+v,three)
    param('Arm'+s+'A',(0,5,12,20,23,25,27,30))
    param('Ear'+s,three)
for v in ['EyeBallX','EyeBallY','MouthForm','HairFront','HairSide','ClothSway','TailSway','TailCurl']:param(v,three)
param('MouthOpenY',(0,.25,.5,.75,1));param('Cheek',(0,1));param('Breath',(0,1))
@lru_cache(None)
def band(names):
    j=len(sec['keyform_binding_band.counts'])
    add('keyform_binding_band',begin_indices=len(sec['keyform_binding_index.indices']) if names else 0,counts=len(names))
    sec['keyform_binding_index.indices'].extend(list(params).index(n) for n in names)
    return j
def frames(names):
    # In a Cubism keyform grid the first binding changes fastest.
    for v in itertools.product(*(params[n] for n in reversed(names))):
        yield dict(zip(names,reversed(v)))
part_names=list(dict.fromkeys([part_name(i) for i in range(76)]+['PartBlush']))
for j,p in enumerate(part_names):
    add('part',ids=p,keyform_binding_band_indices=band(()),keyform_begin_indices=j,keyform_counts=1,visibles=True,enables=True,parent_part_indices=-1)
    add('part_keyform',draw_orders=500)
warps=[]
def in_parent(points,parent):
    if parent<0:return (points-center)/W
    x,y,w,h=warps[parent]
    return (points-[x,y])/[w,h]
def warp(name,names,bounds,rows,cols,parent,fn):
    j=len(warps); x,y,w,h=bounds
    grid=np.array([(x+u*w/cols,y+v*h/rows) for v in range(rows+1) for u in range(cols+1)])
    first=len(sec['warp_deformer_keyform.opacities'])
    for f in frames(names):
        xy=fn(grid.copy(),f);add('warp_deformer_keyform',opacities=1,keyform_position_begin_indices=pos(in_parent(xy,parent)))
    size=len(sec['warp_deformer_keyform.opacities'])-first; b=band(names)
    add('deformer',ids=name,keyform_binding_band_indices=b,visibles=True,enables=True,parent_part_indices=-1,parent_deformer_indices=parent,types=0,specific_indices=j)
    add('warp_deformer',keyform_binding_band_indices=b,keyform_begin_indices=first,keyform_counts=size,vertex_counts=len(grid),rows=rows,cols=cols)
    sec['additional.quad_transforms'].append(True);warps.append(bounds);return j

def body(p,f):
    x,y=p.T.copy(); upper=np.clip((800-y)/1800,0,1); head=np.clip((-1200-y)/500,0,1)
    yaw=f['BodyAngleX']/15;pitch=f['BodyAngleY']/15;roll=f['BodyAngleZ']
    p[:,0]+=yaw*(85*upper+26*head)-.06*abs(yaw)*(x+80)*upper
    p[:,1]+=-70*pitch*upper-(15+11*head)*upper*f['Breath']
    return rotate(p,[-80,-20],-.55*roll*np.clip((1200-y)/1650,.05,1))
root=warp('BodyTurnAndBreath',('BodyAngleX','BodyAngleY','BodyAngleZ','Breath'),(-2300,-3100,4600,5900),10,6,-1,body)
head=warp('HeadTilt',('AngleZ',),(-1300,-2900,2500,2000),4,4,root,lambda p,f:rotate(p,[-90,-1310],-.73*f['AngleZ']))

order=sorted(range(76),key=lambda i:by_id[i]['stack'])
order.insert(order.index(12)+1,76)
order.insert(order.index(42)+1,77)
for under in (48,49,53,54):
    order.remove(under)
    order.insert(order.index(8),under)
order.remove(69)
order.append(69)
order.insert(order.index(45),78)
for tuft in (85,86,83,84,79,80):order.insert(order.index(12),tuft)
for sleeve_id,hand_id in ((6,7),(8,9)):
    order.remove(hand_id)
front=order.index(0)+1
order[front:front]=[7,81,9,82]
# Protect the mouth opening and keep the eyes inside their sclera during a wink.
order_value={idx:300+2*r for r,idx in enumerate(order)}
# Position reference, gaze, tilt and spring motion all live in the compiled rig.
hair=list(range(13,20))+list(range(45,51))+list(range(53,67))+[70,71]
lip=by_id[42]; lipuv=lip['uv']; liptri=np.array(lip['mesh']['indices']).reshape(-1,3)
lipalpha=np.asarray(Image.open('layers/42.png'))[:,:,3]
samples=np.linspace(40,135,17); weights=[]
for x in samples:
    span=np.where(lipalpha[40:120,round(x)]<20)[0]+40
    pair=[]
    for y in (min(span),max(span)):
        uv=np.array([x/170,y/159])
        for tri in liptri:
            a,b,c=lipuv[tri]; matrix=np.stack([b-a,c-a],axis=1)
            if abs(np.linalg.det(matrix))<1e-9:continue
            v,w=np.linalg.solve(matrix,uv-a)
            if min(v,w,1-v-w)>=-1e-6:
                pair.append((tri,np.array([1-v-w,v,w])))
                break
    assert len(pair)==2;weights.append(pair)
line_uv=np.array([(x,y) for x in np.linspace(0,1,len(samples)) for y in (0,1)])
line_idx=[v for j in range(0,len(line_uv)-2,2) for v in (j,j+2,j+1,j+1,j+2,j+3)]
def axes(i):
    a=[]
    if 12<=i<=71 or i>=76:a+=['AngleX','AngleY']
    if 20<=i<=41:
        s='R' if i<31 else 'L';a+=['Eye'+s+'Open','Eye'+s+'Smile']
        if i in (29,30,33,34):a+=['EyeBallX','EyeBallY']
    if i in (42,43,77):a+=['MouthForm','MouthOpenY']
    if i in (67,68):
        s='R' if i==67 else 'L';a+=['Brow'+s+'Y','Brow'+s+'Angle','Brow'+s+'Form']
    if i in (51,52):a+=['Ear'+('L' if i==51 else 'R')]
    if i==3:a+=['TailSway','TailCurl']
    if i in hair:a+=['HairFront' if i in (13,14,15,16,19,57,58,59,60,61,62,63,64,65,66) else 'HairSide']
    if i in (69,78):a+=['HairFront']
    if i in (79,80,83,84,85,86):a+=['HairSide']
    if i in (6,7,8,9):a+=['Arm'+('L' if i<8 else 'R')+'A','ClothSway']
    if i in (0,1,2,4,73,75):a+=['ClothSway']
    if i==76:a+=['Cheek']
    return tuple(a)
def artpose(i,f):
    source=12 if i==76 else 42 if i==77 else 65 if i==78 else 55 if i in (79,83,85) else 70 if i in (80,84,86) else i
    n=by_id[source];states=[]
    if 'AngleX' in f:states.append(('Head:: Yaw-Pitch',int(4+f['AngleX']/7.5),int(1+f['AngleY']/30)))
    if i in range(20,42):
        s='R' if i<=30 else 'L'; side=-1 if s=='R' else 1
        opened=f['Eye'+s+'Open']; smile=f['Eye'+s+'Smile']
        states.append(('Eye:: '+('Right' if s=='R' else 'Left')+':: Blink',round((1-opened)*4),0))
    if i in (42,43,77):
        states.append(('Mouth:: Shape',int(f['MouthForm']+1),round(f['MouthOpenY']*4)))
    if i in hair:
        key='HairFront' if 'HairFront' in f else 'HairSide'
        physname=n['name']
        if i in range(13,20):physname=physname.replace(':: Shadow','')
        physname=physname+':: Physics'
        if physname in {p['name'] for p in raw['param']}:
            states.append((physname,1+int(f[key]),1))
    xy=vertices(source,states); a=1.
    if i in hair:xy=volume(i,style(i,xy),rest(i))
    if i in range(20,42):
        # A smiling eye arches from the corners while its iris follows the pointer.
        centerx=-244 if side<0 else 73
        centerx+=f['AngleX']*3
        d=(xy[:,0]-centerx)/100
        xy[:,1]+=smile*(8+6*np.clip(abs(d),0,1))-smile*16*np.clip(1-d*d,0,1)*(1-opened)
        if i in (29,30,33,34):
            xy[:,0]+=f['EyeBallX']*29;xy[:,1]-=f['EyeBallY']*19
        if i in (28,29,30,32,33,34):a=min(1,opened*6)
    if i==43 and f['MouthOpenY']==0:a=0
    if i==77:
        mid=np.array([np.mean([w@xy[tri] for tri,w in pair],axis=0) for pair in weights])
        # A smooth tapered ink stroke keeps quiet speech and the resting smile legible.
        xx=mid[:,0]; mid[:,1]=np.polyval(np.polyfit(xx,mid[:,1],3),xx)
        xy=np.repeat(mid,2,axis=0);xy[::2,1]-=1.9;xy[1::2,1]+=1.9
        a=max(0,1-f['MouthOpenY']*4)
    if i in (67,68):
        s='R' if i==67 else 'L'; sign=-1 if s=='R' else 1
        cen=xy.mean(axis=0); dx=(xy[:,0]-cen[0])/95
        xy[:,1]+=-31*f['Brow'+s+'Y']-15*f['Brow'+s+'Angle']*sign*dx-9*f['Brow'+s+'Form']*(1-np.minimum(1,dx*dx))
    if i in (51,52):
        side=1 if i==51 else -1; k=f['Ear'+('L' if i==51 else 'R')]
        px=xy[np.argsort(xy[:,1])[-10:]].mean(0)
        xy[:,0]=px[0]+(xy[:,0]-px[0])*1.15
        xy[:,1]=px[1]+(xy[:,1]-px[1])*.72
        pivot=px+np.array([0,-150]); xy=rotate(xy,pivot,side*(-10*k if k>=0 else -39*k))
    if i==3:
        # Swing around the hip, with the brush counter-bending at the tip.
        pivot=np.array([24.,45.]);t=np.clip((xy[:,0]-pivot[0])/1420,0,1)
        xy=rotate(xy,pivot,-49+f['TailSway']*(9+8*t))
        xy+=np.column_stack([-72*t*t,-153*t*t])*f['TailCurl']
    if i in hair:
        sway=f['HairFront'] if 'HairFront' in f else f['HairSide']
        # Use the same landmark for a lock, the highlight on it and its shadow.
        t=np.clip((xy[:,1]+2080)/720,0,1)
        xy[:,0]+=sway*(15 if 'HairFront' in f else 38)*t*t
    if i==69:
        # Attach the clip to the outer bang in the bang's animated triangle.
        target,_=artpose(59,f)
        uv=by_id[59]['uv']; mount=np.array([.72,.44])
        for tri in np.array(by_id[59]['mesh']['indices']).reshape(-1,3):
            basis=np.column_stack((uv[tri],np.ones(3)))
            if abs(np.linalg.det(basis))<1e-8:continue
            bary=np.linalg.solve(basis.T,[*mount,1])
            if min(bary)>=-1e-6:break
        else:raise ValueError('clip lies outside its hair mesh')
        # Transform both the mounting point and the barrette with the lock.
        frame=np.linalg.solve(basis,target[tri])
        local=(by_id[i]['uv']-[.46,.49])*[283,133]*.81
        local=rotate(local,[0,0],38)
        xy=bary@target[tri]+(local/[278,546])@frame[:2]
    if i==78:
        # Follow the crown through head turns. Only the free end bobs.
        roots=np.argsort(rest(65)[:,1])[:9]
        delta=np.mean(xy[roots]-rest(65)[roots],axis=0)
        xy=crown_uv*[278,172]+[-323,-2293]+delta
        tip=(1-crown_uv[:,0])**2
        xy[:,0]+=f['HairFront']*tip*12
        xy[:,1]+=f['HairFront']*tip*19
    if i in (0,5,72,74):xy=fit(i,xy)
    if i in (0,1,2,4,73,75):
        w=np.clip((xy[:,1]+374)/834,0,1) if i==0 else np.clip((xy[:,1]+650)/950,0,1)
        xy[:,0]+=f['ClothSway']*64*w*w
    if i in (6,7,8,9):
        side='L' if i<8 else 'R'
        xy=arm_pose(i,f['Arm'+side+'A'],f['ClothSway'],xy if i in (7,9) else None)
    if i in (79,80,83,84,85,86):
        side=-1 if i in (79,83,85) else 1
        specs={79:(-325,-2000,305,500),80:(165,-2070,340,480),
               83:(-440,-1710,385,650),84:(270,-1740,410,660),
               85:(-500,-1335,350,780),86:(340,-1350,370,850)}
        ax,ay,width,height=specs[i];anchor=np.array([ax,ay])
        delta=np.average(xy-rest(source),axis=0,weights=np.exp(-((rest(source)[:,1]+1930)/255)**2))
        u,v=tuft_uv.T
        yaw=f['AngleX']/30
        x=u*width*(1-.10*abs(yaw))
        y=v*height+u*(45 if side<0 else -25)
        x+=side*12*np.sin(v*np.pi*1.5)*u
        xy=anchor+delta+np.column_stack((side*x,y))
        xy[:,0]+=f['HairSide']*v**1.6*(26 if i in (79,80) else 42)
        xy[:,1]+=side*f['HairSide']*u**2*14
    if i in (1,2,4,73,75):a=0
    if i==76:a=f['Cheek']
    return xy,a

crown_uv=np.array([(u,v) for v in (0,0.5,1) for u in (0,.25,.5,.75,1)])
crown_idx=[j for row in (0,5) for col in range(4) for k in [row+col] for j in (k,k+1,k+5,k+5,k+1,k+6)]
for i in range(87):
    base={81:6,82:8}.get(i,i)
    source=12 if i==76 else 42 if i==77 else 65 if i==78 else 55 if i in (79,83,85) else 70 if i in (80,84,86) else base
    n=by_id[source]; names=axes(base); parent=head if 12<=i<=71 or 76<=i<=80 or i>=83 else root
    if base in (6,8):
        # The forearm crosses in front of the skirt while the shoulder stays
        # tucked beneath the bodice. The shared elbow row is exactly coincident.
        region=arm_uv[:,1]>=.63 if i>=81 else arm_uv[:,1]<=.63
        arm_indices=np.array(arm_tris).reshape(-1,3)
        arm_indices=(arm_indices[region[arm_indices].all(axis=1)]-np.flatnonzero(region)[0]).ravel().tolist()
    start=len(sec['art_mesh_keyform.opacities'])
    for f in frames(names):
        xy,alpha=artpose(base,f)
        if base in (6,8):xy=xy[region]
        add('art_mesh_keyform',opacities=alpha,draw_orders=order_value[i],keyform_position_begin_indices=pos(in_parent(xy,parent)))
    uv=arm_uv[region].copy() if base in (6,8) else line_uv.copy() if i==77 else crown_uv.copy() if i==78 else tuft_uv.copy() if i>=79 else n['uv'].copy(); pl=placement[str(base)]
    uv=(uv*pl['size']+[pl['x'],pl['y']])/2048
    idx=arm_indices if base in (6,8) else line_idx if i==77 else crown_idx if i==78 else tuft_tris if i>=79 else n['mesh']['indices']; mask=[parts[t['source']] for t in n.get('masks',[])]
    if i in (29,30):mask=[28]
    if i in (33,34):mask=[32]
    if i==19:mask=[12]
    if base in (6,8,76,78,79,80,83,84,85,86):mask=[]
    flags=4
    if n.get('blend_mode')=='Multiply' or 13<=i<=19:flags|=2
    name='ArtForearmLeft' if i==81 else 'ArtForearmRight' if i==82 else 'ArtTempleTuftRight' if i==79 else 'ArtTempleTuftLeft' if i==80 else 'ArtCrownWisp' if i==78 else 'ArtManeLayer'+str(i) if i>=83 else 'ArtWarmBlush' if i==76 else 'ArtSmileLine' if i==77 else 'ArtCrescentHairpin' if i==69 else mesh_name(i)
    add('art_mesh',ids=name,keyform_binding_band_indices=band(names),keyform_begin_indices=start,keyform_counts=len(sec['art_mesh_keyform.opacities'])-start,visibles=True,enables=True,parent_part_indices=part_names.index('PartBlush' if i==76 else part_name(source)),parent_deformer_indices=parent,texture_indices=pl['page'],drawable_flags=flags,position_index_counts=len(uv),uv_begin_indices=len(sec['uv.xys']),position_index_begin_indices=len(sec['position_index.indices']),vertex_counts=len(idx),mask_begin_indices=len(sec['drawable_mask.art_mesh_indices']) if mask else 0,mask_counts=len(mask))
    sec['uv.xys'].extend(uv.ravel());sec['position_index.indices'].extend(idx);sec['drawable_mask.art_mesh_indices'].extend(mask)
add('draw_order_group',object_begin_indices=0,object_counts=len(order),object_total_counts=len(order),min_draw_orders=max(order_value.values()),max_draw_orders=min(order_value.values()))
for i in order:add('draw_order_group_object',types=0,indices=i,group_indices=-1)
for e in SECTION_LAYOUT:
    if e.elem_type=='runtime':continue
    col=sec[e.name]
    assert m.counts[e.count_idx] in (0,len(col)),e.name
    m.counts[e.count_idx]=len(col)
    m[e.name]=col
m['additional.quad_transforms']=sec['additional.quad_transforms']
m.to_file(out/'NovaFox.moc3')
# Some readers require the last (empty) section offset to precede end-of-file.
print(m.summary())
def writej(name,j): (out/name).write_text(json.dumps(j,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
writej('NovaFox.cdi3.json',{'Version':3,'Parameters':[{'Id':'Param'+p,'GroupId':'','Name':re.sub('([a-z])([A-Z])',r'\1 \2',p)} for p in params],'ParameterGroups':[],'Parts':[{'Id':p,'Name':re.sub('([a-z])([A-Z])',r'\1 \2',p[4:])} for p in part_names]})

