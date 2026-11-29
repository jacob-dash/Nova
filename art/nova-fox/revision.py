from functools import lru_cache
from PIL import Image, ImageDraw, ImageChops
import cv2
import numpy as np
from source import vertices,by_id

def curve(points, steps=60):
    a,b,c,d=np.asarray(points)
    t=np.linspace(0,1,steps)[:,None]
    return (1-t)**3*a+3*t*(1-t)**2*b+3*t*t*(1-t)*c+t**3*d

def forelock():
    # A single springy crown lock with a rounded turn and a fine tapered tip.
    s=4; w,h=212,131
    shape=np.vstack([curve([(191,125),(153,110),(145,59),(117,43)]),
        curve([(117,43),(89,27),(45,28),(27,65)]),
        curve([(27,65),(23,43),(40,12),(74,9)]),
        curve([(74,9),(135,1),(154,67),(166,92)]),
        curve([(166,92),(174,107),(184,118),(191,125)])])
    mask=Image.new('L',(w*s,h*s));md=ImageDraw.Draw(mask)
    md.polygon([tuple(pt*s) for pt in shape],fill=255)
    y,x=np.indices((h*s,w*s))/s
    v=np.clip(.77-x/460+.17*np.cos((x+y)/31),0,1)
    a=np.empty((h*s,w*s,4),dtype='uint8')
    for k,(lo,hi) in enumerate([(200,255),(99,185),(67,112)]):a[:,:,k]=lo+(hi-lo)*v
    a[:,:,3]=np.array(mask)
    im=Image.fromarray(a);draw=ImageDraw.Draw(im)
    draw.line([tuple(pt*s) for pt in shape[:180]],fill='#ac6347',width=2*s)
    shine=curve([(43,31),(53,18),(76,12),(93,14)])
    draw.line([tuple(pt*s) for pt in shine],fill='#ffcf88',width=2*s)
    return im.resize((w,h),Image.Resampling.LANCZOS)

# These cuts follow the painted strands. Each lock ends at its own point.
cuts={
    57:[(-.04,.74),(.00,.89),(.07,.95),(.15,.995),(.11,.87),(.23,.92),(.37,.84),(.43,.75),(1.03,.69)],
    59:[(-.03,.69),(.66,.67),(.68,.78),(.70,.83),(.74,.82),(.81,.91),(.85,.98),(.96,.91),(1.04,.72)],
    61:[(-.03,.60),(.08,.71),(.13,.84),(.13,.96),(.33,.90),(.44,.77),(.49,.70),(.51,.78),(.61,.82),(.77,.64),(1.03,.63)],
    63:[(-.04,.69),(.29,.68),(.39,.80),(.48,.86),(.49,.76),(.66,.81),(.86,.94),(.94,.81),(1.03,.68)],
    65:[(-.03,.59),(.13,.76),(.45,.89),(.73,.995),(.73,.91),(.74,.84),(.83,.77),(.87,.84),(.91,.85),(1.04,.57)]
}
def trim(im,points):
    from scipy.interpolate import PchipInterpolator
    p=np.array(points);w,h=im.size
    xs,ys=PchipInterpolator(np.arange(len(p)),p)(np.linspace(0,len(p)-1,w*2)).T
    edge=list(zip(xs*w*2,ys*h*2))
    mask=Image.new('L',(w*2,h*2));d=ImageDraw.Draw(mask)
    d.polygon([(0,0),(2*w,0),*edge[::-1]],fill=255)
    aa=mask.resize((w,h),Image.Resampling.LANCZOS)
    line=Image.new('RGBA',(w*2,h*2));ImageDraw.Draw(line).line(edge, fill=(144,67,53,170),width=5)
    old=im.getchannel('A');im=Image.alpha_composite(im,line.resize(im.size,Image.Resampling.LANCZOS))
    im.putalpha(ImageChops.multiply(old,aa));return im

def cloth(im):
    a=np.array(im)
    # Undo the original cord and redraw the wrap edge through to the side seam.
    rgb=a[:,:,:3].copy(); paper=tuple(rgb[285,355].tolist()); s=2
    patch=Image.new('RGBA',(720*s,921*s));d=ImageDraw.Draw(patch)
    d.polygon([(x*s,y*s) for x,y in [(245,143),(467,143),(472,292),(245,292)]],fill=paper)
    def stroke(path,fill,width):
        d.line([tuple(p*s) for p in path],fill=fill,width=width*s,joint='curve')
    lapel=curve([(373,144),(303,221),(130,320),(12,413)])
    stroke(lapel,'#585568',19);stroke(lapel,'#bf9c91',12);stroke(lapel,'#f4dccc',6)
    # Match the existing overlap above the painted patch.
    top=curve([(472,9),(450,53),(417,99),(373,144)])
    stroke(top,'#585568',19);stroke(top,'#bf9c91',12);stroke(top,'#f4dccc',6)
    left=curve([(249,9),(271,47),(310,102),(361,153)])
    stroke(left,'#595568',14);stroke(left,'#c2a49a',8)
    patch=patch.resize(im.size,Image.Resampling.LANCZOS)
    result=Image.alpha_composite(im,patch);result.putalpha(im.getchannel('A'));return result

def skirt(im):
    a=np.array(im); rgb=a[:,:,:3].copy()
    hsv=cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    y,x=np.indices(hsv.shape[:2]); opacity=a[:,:,3]
    # Beads and the stitched stars are locally bright against the silk.
    ink=((y>590)&(opacity>40)&((hsv[:,:,1]<100)|(rgb[:,:,0]>110))).astype('uint8')*255
    ink=cv2.dilate(ink,np.ones((7,7),np.uint8));ink[opacity==0]=0
    rgb=cv2.inpaint(rgb,ink,8,cv2.INPAINT_TELEA)
    v=rgb[:,:,1].astype(float)/255
    stops=[0,.12,.25,.44,.66,1]
    colors=np.array([[28,25,39],[44,40,54],[57,54,72],[73,69,89],[95,88,108],[132,120,133]])
    for k in range(3):a[:,:,k]=np.interp(v,stops,colors[:,k])
    return Image.fromarray(a)

def paint_part(i,im):
    if i in cuts:return trim(im,cuts[i])
    if i in (13,14,15,16,19):
        # The cast shadows have the same cut as the locks above.
        return trim(im,cuts[{13:61,14:63,15:57,16:59,19:65}[i]])
    if i in (56,58,60,62,64,66,71):
        im.putalpha(im.getchannel('A').point(lambda v:int(v*.47)))
    if i==0:return skirt(im)
    if i==5:return cloth(im)
    if i in (72,74):
        # Plain knit tights. Continue the existing painted leg shading under
        # the skirt, sampling across the thigh by its local width.
        a=np.array(im); luma=cv2.cvtColor(a[:,:,:3],cv2.COLOR_RGB2GRAY).astype(float)
        alpha=a[:,:,3]; band=np.where(alpha[1060]>100)[0]
        for y in range(1060):
            row=np.where(alpha[y]>0)[0]
            if len(row)>1:
                luma[y,row]=np.interp(np.linspace(band[0],band[-1],len(row)),band,luma[1060,band])
        stops=[0,80,145,185,221,255]
        colors=np.array([[27,25,39],[41,38,51],[55,50,65],[65,59,76],[81,74,91],[99,90,105]])
        coverage=np.arange(len(a))[:,None]<2240
        coverage=coverage|((np.arange(len(a))[:,None]<2490)&(luma>160))
        for k in range(3):
            a[:,:,k]=np.where(coverage,np.interp(luma,stops,colors[:,k]),a[:,:,k])
        return Image.fromarray(a)
    return im

@lru_cache(None)
def rest(i):
    return vertices(i,[('Head:: Yaw-Pitch',4,1)])

def style(i,xy):
    ref=rest(i);x,y=ref.T
    # Use the same rest-space warp for every strand, highlight and cast shadow.
    # Stronger movement toward the ends keeps the roots joined through motion.
    spec=[((13,61,62),-88,-53),((14,63,64),93,-97),
          ((15,57,58),-44,2),((16,59,60),-8,-6),((19,65,66),28,53)]
    t=np.clip((y+2130)/475,0,1.3)
    for group,dx,dy in spec:
        if i in group:
            xy[:,0]+=dx*t**1.45+52*np.sin(t*np.pi)
            xy[:,1]+=dy*t**1.5
            return xy
    locks={45:(470,42),50:(470,42),46:(660,-182),47:(790,227),
           48:(550,131),49:(480,-134),53:(340,146),54:(295,-121),
           55:(145,-76),56:(145,-76),18:(145,-76),
           70:(218,96),71:(218,96),17:(218,96)}
    if i in locks:
        dy,dx=locks[i];t=np.clip((y+2000)/715,0,1.35)
        xy[:,1]+=dy*t**1.55
        xy[:,0]+=dx*t**1.7
        if i in (45,50):
            xy[:,0]+=(x+75)*.10*t
        elif i in (46,47,48,49,53,54):
            side=np.sign(dx)
            xy[:,0]+=side*(58*np.sin(t*3.6)-36*np.sin(t*6))
            tip=np.maximum(t-.50,0)
            xy[:,0]+=side*310*tip**2
            xy[:,1]-=140*tip**2
        elif i in (55,56,18,70,71,17):
            tip=np.clip((y+1680)/360,0,1.15)
            xy[:,0]+=np.sign(dx)*132*tip**2
            xy[:,1]-=65*tip**2
    return xy
