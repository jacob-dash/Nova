"""Layered, individually articulated honey-blonde locks for Nova."""
import numpy as np
import cv2
from PIL import Image, ImageDraw, ImageFilter
from revision import curve


def bezier(start, segments):
    points=[]
    for segment in segments:
        points.extend(curve([start,*segment],45))
        start=segment[-1]
    return np.asarray(points)


class Painter:
    def __init__(self,w,h,s=3):
        self.w,self.h,self.s=w,h,s
        self.im=Image.new('RGBA',(w*s,h*s))

    def region(self,start,segments,fill,ink=None,width=1.6):
        points=bezier(start,segments)*self.s
        d=ImageDraw.Draw(self.im)
        d.polygon([tuple(p) for p in points],fill=fill)
        if ink:d.line([tuple(p) for p in points]+[tuple(points[0])],fill=ink,width=round(width*self.s),joint='curve')

    def stroke(self,start,segments,fill,width=1.3,taper=True):
        pts=bezier(start,segments)*self.s;d=ImageDraw.Draw(self.im)
        for j in range(len(pts)-1):
            t=j/(len(pts)-1)
            r=(np.sin(np.pi*t)**.4 if taper else 1)*width*self.s
            d.line([tuple(pts[j]),tuple(pts[j+1])],fill=fill,width=max(1,round(r)))


def tuft(i):
    # The two tiers have different silhouettes; they overlap as a mane rather
    # than repeating one stamped lock down both sides of the face.
    lower=i in (85,86)
    mid=i in (83,84)
    w,h=420,700
    p=Painter(w,h)
    if lower:
        start=(32,8)
        shape=[[(103,47),(144,139),(175,205)],[(230,306),(295,333),(362,300)],
            [(339,369),(281,397),(232,357)],[(245,455),(315,529),(399,527)],
            [(359,584),(276,590),(212,520)],[(230,596),(263,654),(311,687)],
            [(219,654),(152,591),(131,508)],[(116,576),(127,633),(153,686)],
            [(81,606),(71,506),(81,424)],[(49,278),(26,141),(32,8)]]
    elif mid:
        start=(14,5)
        shape=[[(78,40),(133,111),(210,143)],[(281,175),(349,174),(395,134)],
            [(387,221),(324,260),(257,235)],[(287,311),(350,369),(410,343)],
            [(398,420),(330,454),(267,412)],[(279,501),(326,578),(373,607)],
            [(313,613),(258,565),(220,512)],[(225,593),(249,644),(283,690)],
            [(184,643),(115,527),(105,421)],[(57,246),(23,118),(14,5)]]
    else:
        start=(10,5)
        shape=[[(68,22),(122,90),(209,110)],[(275,132),(332,123),(387,78)],
            [(371,150),(308,177),(248,161)],[(294,221),(350,238),(410,210)],
            [(391,285),(315,316),(255,280)],[(284,357),(332,407),(377,389)],
            [(347,455),(275,479),(230,417)],[(213,489),(253,601),(289,666)],
            [(204,625),(152,546),(127,436)],[(57,262),(20,109),(10,5)]]
    outline=bezier(start,shape)
    mask=Image.new('L',p.im.size);ImageDraw.Draw(mask).polygon([tuple(pt*p.s) for pt in outline],fill=255)
    yy,xx=np.mgrid[:h*p.s,:w*p.s];u=xx/(w*p.s);v=yy/(h*p.s)
    shade=np.clip(.10+.49*v+.19*np.sin(u*3+v*4)-.12*u,0,1)
    top=np.array([255,211,161.]);bottom=np.array([183,112,132.])
    a=np.zeros((h*p.s,w*p.s,4),'uint8');a[:,:,:3]=top+(bottom-top)*shade[:,:,None];a[:,:,3]=np.array(mask)
    p.im=Image.fromarray(a)
    if lower:
        curls=[((94,102),[[(163,288),(279,405),(362,300)],[(322,399),(274,412),(215,358)],[(149,247),(118,155),(94,102)]]),
            ((143,305),[[(207,488),(301,588),(399,527)],[(349,598),(264,591),(205,518)],[(162,428),(150,347),(143,305)]]),
            ((147,462),[[(184,590),(257,666),(311,687)],[(220,658),(163,591),(131,508)],[(137,486),(143,471),(147,462)]])]
    elif mid:
        curls=[((67,78),[[(162,206),(303,290),(395,134)],[(363,247),(301,276),(235,232)],[(160,178),(101,111),(67,78)]]),
            ((126,242),[[(211,396),(335,483),(410,343)],[(378,445),(312,479),(248,409)],[(190,347),(150,283),(126,242)]]),
            ((160,407),[[(235,549),(312,603),(373,607)],[(313,627),(252,576),(220,512)],[(190,463),(172,430),(160,407)]])]
    else:
        curls=[((66,64),[[(150,160),(302,204),(387,78)],[(353,172),(293,194),(230,158)],[(153,124),(101,87),(66,64)]]),
            ((113,181),[[(204,281),(335,337),(410,210)],[(372,314),(309,335),(238,281)],[(183,241),(139,206),(113,181)]]),
            ((143,310),[[(227,429),(324,487),(377,389)],[(343,475),(275,500),(216,418)],[(182,373),(156,331),(143,310)]])]
    for n,(s,segments) in enumerate(curls):
        # A broad shadow under each curled lock makes the tier legible even
        # in the small live companion, with a warmer reflected edge.
        p.region(s,segments,[(191,124,135,255),(185,116,132,255),(177,107,129,255),(170,103,126,255),(162,97,123,255)][n])
        first=segments[0]
        p.stroke(s,[first],(119,72,97,195),1.6)
        # Split a few fine strands from the broad masses, with tapered ends.
        shift=np.array([8.,-13.])
        p.stroke(tuple(np.array(s)+shift),[[tuple(np.array(z)+shift) for z in first]],(255,223,177,150),2.7)
    # Long root-to-tip flow rather than uniform parallel hatching.
    p.stroke((55,48),[[(89,157),(100,252),(150,346)]],(255,228,182,170),4.5)
    p.stroke((63,68),[[(102,196),(117,282),(163,351)]],(255,235,194,100),1.8)
    p.stroke((104,166),[[(139,254),(153,343),(198,399)]],(134,79,103,135),1.1)
    p.stroke((139,320),[[(160,428),(181,497),(222,547)]],(255,212,168,130),3.0)
    # Outline only the exposed tips. Root edges blend into the surrounding hair.
    d=ImageDraw.Draw(p.im)
    begin=70 if lower else 65
    d.line([tuple(pt*p.s) for pt in outline[begin:-60]],fill=(105,65,86,235),width=round(2.0*p.s),joint='curve')
    p.im.putalpha(mask)
    im=p.im.resize((w,h),Image.Resampling.LANCZOS)
    if i in (80,84,86):
        # Small asymmetry changes the rhythm of the locks on the other side.
        im=im.transform(im.size,Image.Transform.AFFINE,(1,.035,-8,0,1,0),Image.Resampling.BICUBIC)
    return im


def native_hair(i,im):
    a=np.array(im);rgb=a[:,:,:3].astype(float)
    l=rgb@np.array([.30,.58,.12])
    colors=np.array([[53,34,48],[92,49,75],[145,80,110],[190,121,139],
                     [225,160,148],[247,193,154],[255,221,177],[255,243,211]])
    out=np.empty_like(rgb)
    for k in range(3):out[:,:,k]=np.interp(l,[0,70,115,150,180,205,230,255],colors[:,k])
    alpha=a[:,:,3]
    if i not in (45,67,68):
        # Clean the old raster fringe into coherent antialiased locks while
        # retaining thin ends; discard isolated brush flecks along the cut.
        alpha=cv2.morphologyEx(alpha,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
        alpha=cv2.GaussianBlur(alpha,(0,0),.72)
        alpha=np.uint8(np.clip((alpha.astype(float)-20)*255/215,0,255))
        a[:,:,3]=alpha
    h,w=alpha.shape;y,x=np.mgrid[:h,:w]
    # Keep original strand ink, adding a small satin highlight along the
    # centre of each fringe lock and a soft rose occlusion at the tapered end.
    if i in (55,57,59,61,63,65,70):
        left=np.array([np.flatnonzero(row>100)[0] if np.any(row>100) else 0 for row in alpha])
        right=np.array([np.flatnonzero(row>100)[-1] if np.any(row>100) else w for row in alpha])
        u=(x-left[:,None])/np.maximum(1,right-left)[:,None];v=y/h
        highlight=np.exp(-((u-.39-.08*np.sin(v*4))/.17)**2)*np.exp(-((v-.37)/.27)**2)*.11
        shade=np.clip((v-.48)/.52,0,1)*.16*(.35+.65*np.clip(u,0,1))
        shade+=.12*np.clip(u,0,1)**4*np.sin(np.pi*np.clip(v,0,1))
        out=out*(1-shade[:,:,None])+np.array([151,85,115])*shade[:,:,None]
        out=out*(1-highlight[:,:,None])+np.array([255,234,190])*highlight[:,:,None]
    inner=cv2.erode(alpha,np.ones((3,3),np.uint8))
    edge=np.clip((alpha.astype(float)-inner)/255,0,.50)[:,:,None]
    out=out*(1-edge)+np.array([103,61,82])*edge
    a[:,:,:3]=np.clip(out,0,255)
    return Image.fromarray(a)


def volume(i,xy,ref):
    """Shared warp for a lock, its highlight and its cast shadow."""
    x,y=ref.T
    # Lift the bulk away from the cheeks and shorten the stringy lower ends.
    back=(45,46,47,48,49,50,53,54)
    if i in back:
        side=np.sign(x+85)
        t=np.clip((y+2100)/1400,0,1.4)
        xy[:,0]+=side*(48*np.sin(np.minimum(t,1)*np.pi*.8)+18*t)
        xy[:,1]-=105*t*t
    front=(13,14,15,16,19,57,58,59,60,61,62,63,64,65,66)
    if i in front:
        # Preserve the part while making the fringe rounder and more buoyant.
        xy[:,0]=-85+(xy[:,0]+85)*1.035
        t=np.clip((y+2180)/650,0,1)
        xy[:,1]-=12*np.sin(t*np.pi)
        for group,dx,dy in [((15,57,58),-28,-10),((16,59,60),25,-21),
                            ((13,61,62),-12,10),((14,63,64),15,-8),
                            ((19,65,66),12,8)]:
            if i in group:
                xy[:,0]+=dx*np.sin(t*np.pi*.73)*t
                xy[:,1]+=dy*t*t
    return xy
