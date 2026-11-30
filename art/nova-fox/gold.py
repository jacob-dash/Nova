import numpy as np
from PIL import Image, ImageDraw
from revision import curve


def grid(columns, rows):
    uv=np.array([(u,v) for v in rows for u in columns])
    tris=[]
    for row in range(len(rows)-1):
        for col in range(len(columns)-1):
            a=row*len(columns)+col;b=a+len(columns)
            tris.extend((a,a+1,b,b,a+1,b+1))
    return uv,tris

rows=np.unique(np.r_[np.linspace(0,.18,10),np.linspace(.18,.43,8),
                     np.linspace(.43,.63,17),np.linspace(.63,1,13)])
arm_uv,arm_tris=grid(np.linspace(0,1,9),rows)
tuft_uv,tuft_tris=grid(np.linspace(0,1,7),np.linspace(0,1,10))

def roll(points,deg):
    a=np.deg2rad(deg);c=np.cos(a);s=np.sin(a)
    return points@np.array([[c,s],[-s,c]])

def direction(degrees):
    return np.array([np.sin(np.deg2rad(degrees)),np.cos(np.deg2rad(degrees))])

def arm_pose(i,value,sway,hand=None):
    side=1 if i in (6,7) else -1
    root=np.array([218 if side==1 else -422,-1085])
    keys=[0,5,12,20,23,25,27,30]
    upper=np.interp(value,keys,[8,14,28,46,51,52,53,56])
    lower=np.interp(value,keys,[15,32,77,137,157,169,184,190])
    wrist_roll=np.interp(value,keys,[0,-2,-5,-5,-10,0,10,12])
    u,f=direction(upper),direction(lower)
    elbow=u*516; wrist=elbow+f*510
    if hand is not None:
        base=np.array([804,-106]) if side==1 else np.array([-846,32])
        local=(hand-base)*[side,1]
        hand_angle=31 if side==1 else 8
        p=wrist+roll(local*.85,-(lower-hand_angle+wrist_roll))
        return p*[side,1]+root
    # Maintain a round elbow. A circular arc is tangent to both bones and
    # wider than the sleeve radius even at the tightest wave pose.
    bend=np.deg2rad(lower-upper); radius=117
    dist=radius*np.tan(bend/2)
    entry=elbow-u*dist;leave=elbow+f*dist
    coords=[]
    for t in rows:
        if t<=.18:
            q=t/.18
            # The medial end sits under the wrap collar while the outer
            # deltoid follows the lifted arm. Each strip shares its neighbours.
            s=arm_uv[:9,0]; uu=s*2-1
            capx=-170+270*s
            capy=-111+26*s+53*s**4
            top=np.column_stack((capx,capy))
            top+=np.outer(s**2,np.array([.15*(upper-8),-.86*(upper-8)]))
            normal=np.array([u[1],-u[0]])
            bottom=138*u+np.outer(uu*104,normal)
            guide=top+.49*(bottom-top)
            guide[:,0]+=20*s**2;guide[:,1]-=5*s
            p=(1-q)**2*top+2*q*(1-q)*guide+q*q*bottom
        else:
            if t<=.43:
                q=(t-.18)/.25;c=(1-q)*138*u+q*(entry-59*u);v=u
            elif t<=.63:
                q=(t-.43)/.20; arc=np.clip((q-.22)/.56,0,1)
                a=np.deg2rad(upper)+arc*bend
                v=np.array([np.sin(a),np.cos(a)])
                c=entry+radius*np.array([u[1]-np.cos(a),np.sin(a)-u[0]])
                if q<.22:c-=(1-q/.22)*59*u
                if q>.78:c+=(q-.78)/.22*59*f
                # Distribute the joint vertices through a short section of
                # straight arm at rest as well as through a fully bent elbow.
            else:
                q=(t-.63)/.37;c=(1-q)*(leave+59*f)+q*wrist;v=f
            n=np.array([v[1],-v[0]])
            width=np.interp(t,[.18,.32,.43,.54,.63,.80,.95,1],[104,93,85,86,89,82,77,78])
            width+=sway*2*np.sin(np.pi*t)
            p=c+np.outer((arm_uv[:9,0]*2-1)*width,n)
        coords.extend(p)
    return np.array(coords)*[side,1]+root

def sleeve():
    w,h=380,1500
    y,x=np.mgrid[:h,:w];u=x/(w-1);v=y/(h-1)
    def mix(a,b,r):
        return a+(b-a)*np.clip(r,0,1)[:,:,None]
    cream=np.array([255.,248.,234.]); shade=np.array([205.,190.,177.])
    weight=.53*(1-u)**2+.17*u**5+.06*np.sin(v*8+u*4)
    # A shallow fold follows the inside elbow, without a spur at the silhouette.
    fold=np.exp(-((v-(.50+.12*(1-u)**1.4))/.016)**2)*u**1.2
    second=np.exp(-((v-(.551+.17*(1-u)**1.5))/.011)**2)*u**2
    longfold=np.exp(-((u-.18-.48*(v-.65))/.075)**2)*np.exp(-((v-.835)/.17)**2)
    weight+=.66*fold+.47*second+.26*longfold
    weight-=.15*np.exp(-((v-(.514+.12*(1-u)**1.4))/.014)**2)*u**1.4
    a=mix(cream,shade,weight)
    skin=mix(np.array([255.,233.,213.]),np.array([246.,199.,177.]),.30*(1-u)**3+.14*np.sin(u*3)**2*v)
    edge=.225-.123*u-.028*np.sin(np.pi*u)
    a=np.where((v<edge)[:,:,None],skin,a)
    def ink(a,band,color,weight=1):
        return mix(a,np.array(color),band*weight)
    a=ink(a,np.exp(-((v-edge)/.0018)**2),[106,95,95],.86)
    a=ink(a,np.exp(-((v-edge-.012)/.00155)**2),[170,155,145],.72)
    cuff=.966-.006*np.cos(u*np.pi)
    a=ink(a,np.exp(-((v-cuff)/.002)**2),[157,142,135],.68)
    a=ink(a,np.exp(-((v-cuff+.0035)/.0017)**2),[255,253,244],.89)
    a=ink(a,np.exp(-((1-v)/.0025)**2),[104,93,94],.95)
    side=np.exp(-(np.minimum(u,1-u)/.010)**2)
    a=ink(a,side,[105,90,89],.91)
    a=ink(a,np.exp(-(v/.0035)**2),[136,104,92],.83)
    return Image.fromarray(np.uint8(np.clip(a,0,255))).convert('RGBA')

def armholes(im):
    # Split the shoulder at the blouse binding. All exposed skin now belongs
    # to the moving shoulder, with no second skin edge drawn across it.
    a=np.array(im);h,w=a.shape[:2]; y,x=np.mgrid[:h,:w]
    ys=[0,50,60,65,75,90,110,130,160,200,240,265,282,300,310]
    l=np.interp(y,ys,[0,0,145,135,131,124,116,107,96,82,72,68,61,49,0])
    r=np.interp(y,ys,[720,720,571,586,591,597,604,610,618,629,640,649,655,672,720])
    a[:,:,3]=(a[:,:,3]*np.clip(x-l+1,0,1)*np.clip(r-x+1,0,1)).astype('uint8')
    # The small correction to the wrap is flat fabric. Match its neighbour
    # exactly, including RGB beneath a previously antialiased patch boundary.
    col=a[305,430,:3]; window=(x>228)&(x<482)&(y>139)&(y<300)
    ivory=window&(a[:,:,0]>=251)&(a[:,:,1]>=245)&(a[:,:,2]>=232)
    a[ivory,:3]=col
    return Image.fromarray(a)

def blonde(im):
    a=np.array(im);rgb=a[:,:,:3].astype(float)
    # Luminance remapping preserves the source brushwork and the fine ink.
    light=rgb@np.array([.30,.58,.12])
    values=[0,50,92,125,153,176,197,220,247,255]
    colors=np.array([[54,35,48],[85,51,65],[137,79,85],[182,115,103],
                     [215,149,112],[238,178,121],[249,201,144],[255,219,166],
                     [255,236,197],[255,245,214]])
    for k in range(3):a[:,:,k]=np.interp(light,values,colors[:,k])
    return Image.fromarray(a)

def temple():
    w,h=368,490;s=3
    def segments(start,paths):
        pts=[]
        for path in paths:
            pts.extend(curve([start,*path]));start=path[-1]
        return [tuple(np.array(p)*s) for p in pts]
    outline=segments((4,8),[
        [(88,19),(129,106),(209,120)],[(250,127),(284,117),(312,89)],
        [(295,150),(256,178),(207,177)],[(238,198),(282,222),(346,192)],
        [(322,248),(270,271),(227,265)],[(241,311),(282,348),(317,339)],
        [(296,368),(255,389),(211,366)],[(197,402),(209,445),(232,479)],
        [(163,454),(116,386),(102,325)],[(41,230),(18,143),(4,8)]])
    mask=Image.new('L',(w*s,h*s));ImageDraw.Draw(mask).polygon(outline,fill=255)
    y,x=np.mgrid[:h*s,:w*s];v=y/(h*s);u=x/(w*s)
    shadow=np.clip(.18+.56*v+.1*np.sin(4*u-7*v)-.17*u,0,1)
    a=np.empty((h*s,w*s,4),'uint8')
    for k,(hi,lo) in enumerate([(255,211),(208,144),(150,123)]):
        a[:,:,k]=hi+(lo-hi)*shadow
    a[:,:,3]=np.array(mask);im=Image.fromarray(a); draw=ImageDraw.Draw(im)
    def region(start,paths,color):
        draw.polygon(segments(start,paths),fill=color)
    region((86,83),[[(136,146),(243,184),(312,89)],[(284,176),(212,202),(161,167)],[(128,144),(105,109),(86,83)]],'#e2aa86')
    region((132,162),[[(185,229),(265,260),(346,192)],[(316,260),(261,284),(213,266)],[(180,241),(152,200),(132,162)]],'#dca386')
    region((137,248),[[(185,318),(251,365),(317,339)],[(293,381),(253,392),(211,366)],[(179,335),(149,289),(137,248)]],'#ce9484')
    # Taper internal ink into the base so the locks disappear into the hair.
    for start,paths in [((94,100),[[(164,169),(238,189),(292,130)]]),
                        ((138,198),[[(192,248),(261,282),(319,227)]]),
                        ((157,290),[[(192,340),(246,381),(284,360)]])]:
        draw.line(segments(start,paths),fill='#c68e76',width=2*s)
    draw.line(outline[60:len(outline)-60],fill='#b37f68',width=3*s,joint='curve')
    im.putalpha(mask)
    return im.resize((w,h),Image.Resampling.LANCZOS)
