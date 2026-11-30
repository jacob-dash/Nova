"""Matte, naturally draped cloth for Nova; dimensions/alpha remain rig-compatible."""
import numpy as np
import cv2
from PIL import Image, ImageDraw, ImageFilter


def bez(points,n=50):
    p=np.asarray(points,float);t=np.linspace(0,1,n)[:,None]
    return (1-t)**3*p[0]+3*(1-t)**2*t*p[1]+3*(1-t)*t*t*p[2]+t**3*p[3]


def closed(start,*segments):
    out=[];prev=start
    for seg in segments:
        out.extend(bez([prev,*seg]));prev=seg[-1]
    return out


class Paint:
    def __init__(self,im,s=3):
        self.im=im.resize((im.width*s,im.height*s),Image.Resampling.BICUBIC)
        self.s=s;self.w=im.width;self.h=im.height
    def pts(self,pts):return [tuple(np.array(p)*self.s) for p in pts]
    def shape(self,points,color,edge=None,width=2):
        d=ImageDraw.Draw(self.im);d.polygon(self.pts(points),fill=color)
        if edge:d.line(self.pts([*points,points[0]]),fill=edge,width=round(width*self.s),joint='curve')
    def field(self,points,colors,stops=None,axis='y',edge='#463145',width=2):
        mask=Image.new('L',self.im.size);ImageDraw.Draw(mask).polygon(self.pts(points),fill=255)
        yy,xx=np.mgrid[:self.im.height,:self.im.width];a=xx if axis=='x' else yy
        region=np.array(points);lo=region[:,0 if axis=='x' else 1].min()*self.s;hi=region[:,0 if axis=='x' else 1].max()*self.s
        t=np.clip((a-lo)/max(1,hi-lo),0,1);stops=stops or np.linspace(0,1,len(colors))
        rgb=np.stack([np.interp(t,stops,np.array(colors)[:,k]) for k in range(3)],2).astype('uint8')
        patch=Image.fromarray(rgb).convert('RGBA');patch.putalpha(mask);self.im=Image.alpha_composite(self.im,patch)
        if edge:ImageDraw.Draw(self.im).line(self.pts([*points,points[0]]),fill=edge,width=round(width*self.s),joint='curve')
    def line(self,points,color,width=2,blur=0):
        lay=Image.new('RGBA',self.im.size);ImageDraw.Draw(lay).line(self.pts(points),fill=color,width=max(1,round(width*self.s)),joint='curve')
        if blur:lay=lay.filter(ImageFilter.GaussianBlur(blur*self.s))
        self.im=Image.alpha_composite(self.im,lay)
    def curve(self,points,color,width=2,blur=0):self.line(bez(points),color,width,blur)
    def stitches(self,points,color='#ba8e7b',width=.7,spacing=8,dash=2.4):
        p=np.asarray(points);d=np.r_[0,np.cumsum(np.linalg.norm(np.diff(p,axis=0),axis=1))]
        for q in np.arange(0,d[-1]-dash,spacing):
            v=np.array([[np.interp(q+z,d,p[:,k]) for k in range(2)] for z in (0,dash)])
            self.line(v,color,width)
    def finish(self,alpha):
        im=self.im.resize((self.w,self.h),Image.Resampling.LANCZOS);im.putalpha(alpha);return im


def body(im):
    a=np.array(im);h,w=a.shape[:2];alpha=im.getchannel('A');y,x=np.mgrid[:h,:w];u=x/w;v=y/h
    # Matte cloth hangs from the shoulder and falls softly into the lower waist.
    # Most structure lives in broad light planes, not drawn under-bust darts.
    light=.61+.13*np.cos((u-.43)*4)-.10*v
    light+=.085*np.exp(-((u-.38)/.31)**2-((v-.32)/.25)**2)
    for ux,vy,slant,amp,spread,reach in [(.15,.49,.22,-.10,.055,.21),
            (.82,.52,-.18,-.13,.044,.23),(.25,.77,-.08,-.12,.037,.19),
            (.69,.79,.12,-.10,.047,.18),(.46,.87,.06,-.07,.034,.11)]:
        axis=u-(ux+slant*(v-vy))
        light+=amp*np.exp(-(axis/spread)**2-((v-vy)/reach)**2)
        light+=.025*np.exp(-((axis-spread*.95)/(spread*1.2))**2-((v-vy)/reach)**2)
    # Small uneven gathers are compressed at the tuck, with rounded crests.
    for ux,vy,angle,strength in [(.27,.79,.10,.07),(.39,.86,-.15,.06),(.67,.82,-.09,.08)]:
        axis=u-ux-angle*(v-vy)
        light-=strength*np.exp(-(axis/.025)**2-((v-vy)/.12)**2)
    light+=.0025*np.sin(x*2.2)*np.sin(y*2.0)
    light=np.clip(light,0,1)
    rgb=np.array([33,30,43])+(np.array([81,75,92])-np.array([33,30,43]))*light[:,:,None]
    out=Image.fromarray(np.uint8(np.clip(rgb,0,255))).convert('RGBA');out.putalpha(alpha);p=Paint(out)
    # Asymmetric low-contrast folds show where the cloth bends and gathers.
    folds=[([(83,367),(118,401),(167,416),(213,421)],10,5),
           ([(635,378),(608,421),(593,466),(561,505)],9,5),
           ([(150,675),(207,702),(267,698),(321,721)],12,6),
           ([(570,709),(519,737),(479,758),(441,783)],10,5),
           ([(227,881),(245,830),(264,795),(277,760)],8,4),
           ([(485,881),(479,827),(460,805),(443,781)],7,4)]
    for pts,width,blur in folds:
        p.curve(pts,(31,28,41,58),width,blur)
        p.curve(np.array(pts)+[1,5],(125,110,129,24),width*.65,blur)
    # The side seam is discreet; it no longer draws a rigid fitted bodice.
    for points in [[(113,365),(148,476),(168,616),(177,753)],[(607,365),(572,486),(558,629),(548,753)]]:
        p.curve(points,(35,31,46,64),1.6,.9)
    # Collar cast shadow sits below a softly curved cut, not a flat V polygon.
    collar=closed((247,8),[(278,50),(315,118),(360,150)],[(407,116),(446,46),(474,8)],
        [(514,34),(551,61),(573,89)],[(577,127),(555,156),(527,182)],
        [(468,236),(408,292),(361,335)],[(310,291),(249,235),(189,183)],
        [(165,160),(143,128),(147,89)],[(170,62),(210,34),(247,8)])
    p.line(np.array(collar)+[0,7],(19,19,30,105),12,4)
    p.field(collar,[[127,55,60],[191,91,77],[170,68,66],[122,45,55]],[0,.25,.65,1],edge='#3a293d',width=2.4)
    # The inside inset is a soft ivory roll around a dark neck opening.
    inset=closed((247,8),[(284,70),(324,128),(360,150)],[(401,120),(445,56),(474,8)],
        [(483,19),(490,29),(499,38)],[(463,98),(407,201),(360,254)],
        [(309,201),(253,101),(220,38)],[(227,27),(238,15),(247,8)])
    p.field(inset,[[250,231,201],[222,193,168],[245,218,185]],[0,.6,1],edge='#765d5b',width=1.7)
    opening=closed((247,8),[(282,65),(323,126),(360,150)],[(405,116),(447,55),(474,8)],
        [(480,14),(481,16),(482,20)],[(443,86),(398,164),(360,206)],
        [(321,163),(278,85),(238,20)],[(242,14),(244,10),(247,8)])
    p.field(opening,[[55,50,67],[37,33,49]],edge='#342d40',width=1.7)
    # Double ivory binding follows each lapel's gentle bend.
    left=bez([(172,96),(166,151),(284,242),(360,309)])
    right=bez([(548,96),(553,151),(436,242),(360,309)])
    for path in [left,right]:
        p.line(path,'#6b3b47',7);p.line(path,'#f5dbb6',4.2)
    for path in [bez([(183,91),(181,145),(290,231),(360,291)]),bez([(537,91),(539,145),(430,231),(360,291)])]:p.line(path,'#ecd1ad',2)
    # Fine saddle stitching on the rust-facing outside edge.
    for path in [bez([(155,94),(151,148),(277,254),(350,319)]),bez([(565,94),(569,148),(443,254),(370,319)])]:p.stitches(path,'#d9997b',.8,8,2)
    p.curve([(164,94),(175,64),(204,39),(234,25)],(242,161,125,95),4)
    p.curve([(556,94),(543,66),(518,44),(486,25)],(238,154,122,75),3)
    # Tails are laid down first; each has a folded underside and a curved edge.
    ltail=closed((348,327),[(345,373),(314,416),(299,487)],[(315,480),(328,471),(341,467)],
        [(354,476),(365,481),(376,484)],[(381,418),(384,370),(375,330)],[(365,326),(355,325),(348,327)])
    rtail=closed((368,331),[(386,371),(401,415),(419,462)],[(431,449),(442,442),(453,442)],
        [(457,450),(463,455),(469,458)],[(447,391),(415,351),(388,324)],[(382,321),(373,325),(368,331)])
    for points,colors in [(ltail,[[192,91,77],[209,113,88],[150,55,57]]),(rtail,[[176,70,64],[218,122,95],[154,55,57]])]:
        p.line(np.array(points)+[1,5],(17,16,29,85),7,3);p.field(points,colors,edge='#593544',width=2.2)
    p.curve([(357,348),(360,388),(335,440),(328,461)],'#e7a17e',3)
    p.curve([(386,346),(402,372),(414,408),(433,437)],'#f0ac85',2.5)
    p.curve([(370,360),(361,402),(360,451),(365,471)],'#8f3d49',4)
    # Soft bowed loops have overlapping fabric, tucked ends, and reflected light.
    loops=[closed((354,319),[(323,298),(280,269),(249,276)],[(232,300),(231,348),(248,370)],
        [(276,372),(314,355),(356,338)],[(365,335),(364,326),(354,319)]),
        closed((373,320),[(407,300),(447,271),(476,280)],[(492,309),(491,352),(475,370)],
        [(445,372),(406,352),(371,337)],[(364,331),(364,326),(373,320)])]
    for n,points in enumerate(loops):
        p.line(np.array(points)+[0,6],(21,18,31,95),9,3)
        p.field(points,[[211,112,86],[185,76,65],[132,47,54],[195,91,72]],[0,.44,.63,1],axis='x' if n==0 else 'y',edge='#573444',width=2.5)
    p.curve([(249,287),(281,281),(317,314),(350,327)],'#edab82',3)
    p.curve([(246,354),(274,350),(315,336),(349,330)],'#9a414a',3)
    p.curve([(477,289),(447,287),(411,316),(380,329)],'#efa880',3)
    p.curve([(476,356),(448,350),(407,335),(379,332)],'#8b3845',3)
    # Central knot and antique gold domed brooch, with a small engraved rim.
    knot=closed((349,311),[(357,304),(374,306),(382,315)],[(386,323),(386,336),(379,344)],
        [(367,347),(355,344),(347,337)],[(344,327),(345,318),(349,311)])
    p.field(knot,[[224,138,106],[183,73,63],[139,48,54]],[0,.5,1],edge='#663a45')
    d=ImageDraw.Draw(p.im);s=p.s
    def ellipse(box,fill,outline=None,width=1):d.ellipse(tuple(z*s for z in box),fill=fill,outline=outline,width=round(width*s))
    ellipse((350,314,382,338),'#6b434a')
    ellipse((352,315,380,336),'#d4a16c')
    ellipse((355,317,377,333),'#f1ce94')
    d.arc(tuple(z*s for z in (355,317,377,333)),190,315,fill='#fff0be',width=2*s)
    d.arc(tuple(z*s for z in (355,317,377,333)),15,150,fill='#b9845b',width=s)
    # Folded button stand and subtly metallic brass buttons.
    p.curve([(365,486),(366,570),(363,670),(365,792)],(26,24,37,180),5)
    p.curve([(373,486),(374,570),(371,670),(373,792)],(102,90,107,100),1.3)
    p.stitches(bez([(377,487),(378,573),(375,672),(377,788)]),'#7b6b7f',.55,10,2)
    for yy in (536,641,746):
        d=ImageDraw.Draw(p.im)
        ellipse((354,yy-8,372,yy+10),'#242131')
        ellipse((355,yy-8,371,yy+7),'#b87860')
        ellipse((358,yy-6,368,yy+4),'#e0a976')
        d.arc(tuple(z*s for z in (357,yy-6,369,yy+5)),190,300,fill='#f6cc91',width=s)
        d.line([(362*s,(yy-2)*s),(364*s,yy*s)],fill='#6a4848',width=s)
    return p.finish(alpha)


def skirt(im):
    a=np.array(im);alpha=im.getchannel('A');h,w=a.shape[:2];y,x=np.mgrid[:h,:w];v=y/(h-1)
    lum=a[:,:,:3]@np.array([.3,.58,.12])
    # Retain the irregular source pleats but roll off their highlights so
    # the material reads as lightly brushed wool rather than polished satin.
    soft=cv2.GaussianBlur(lum,(0,0),2.5)
    lum=.76*soft+.24*lum
    light=np.interp(lum,[0,30,42,54,67,84,110,255],[.06,.13,.26,.43,.58,.73,.86,.94])
    cone=305+455*np.clip((v-.141)/.79,0,1)**1.16
    q=(x-742)/cone
    # Individual recessed pleats open with gravity; their spacing and depth vary.
    opening=np.clip((v-.141)/.48,0,1)
    for center,width,depth,lean in [(-.80,.055,.045,-.035),(-.52,.062,.055,.028),
            (-.14,.047,.045,-.018),(.24,.070,.035,.038),(.61,.054,.049,-.027),(.87,.068,.035,.022)]:
        axis=q-center-lean*np.sin(v*3)
        light-=depth*np.exp(-(axis/width)**2)*opening
        light+=depth*.34*np.exp(-((axis-width*1.1)/(width*1.6))**2)*opening
    light+=.025*np.exp(-((q+.27)/.55)**2-((v-.46)/.45)**2)
    colors=np.array([[61,35,47],[96,43,51],[133,56,57],[162,71,62],[184,89,72],[207,116,88]])
    for k in range(3):a[:,:,k]=np.interp(np.clip(light,0,1),[0,.18,.38,.58,.79,1],colors[:,k])
    grain=(np.sin(x*2.1)*np.sin(y*1.9))[:,:,None]*.35
    a[:,:,:3]=np.clip(a[:,:,:3].astype(float)+grain,0,255)
    bottoms=np.array([np.flatnonzero(a[:,j,3]>150)[-1] if np.any(a[:,j,3]>150) else h for j in range(w)])
    dist=bottoms[None,:]-y
    # A turned fabric hem follows the source fold contours, with muted piping.
    band=(dist>=7)&(dist<54)&(y>h*.53)
    a[band,:3]=np.clip(a[band,:3].astype(float)*.91,0,255)
    for center,width in [(22,4.3),(37,3.1)]:
        mask=np.clip(1-np.abs(dist-center)/width,0,1)*(y>h*.53)*.83
        color=np.array([226,199,167])[None,None,:]*(.80+.20*np.clip(light,0,1)[:,:,None])
        a[:,:,:3]=a[:,:,:3]*(1-mask[:,:,None])+color*mask[:,:,None]
    stitch=((x%12)<3)&(np.abs(dist-48)<.7)&(y>h*.53)
    a[stitch,:3]=(a[stitch,:3]*.84+np.array([195,137,108])*.16).astype('uint8')
    # A narrow ordinary waistband follows the lowered natural waist.
    top=.141*h+2.5*np.sin((x/w-.46)*np.pi)
    belt=y<top
    depth=np.clip(y/(h*.141),0,1)
    shade=.46+.12*np.exp(-((depth-.28)/.31)**2)-.13*depth+.035*np.cos(x/w*8)
    belt_rgb=np.array([35,30,43])+(np.array([77,61,76])-np.array([35,30,43]))*shade[:,:,None]
    a[:,:,:3]=np.where(belt[:,:,None],belt_rgb,a[:,:,:3])
    seam=np.exp(-((y-top)/2.1)**2)*.60
    a[:,:,:3]=a[:,:,:3]*(1-seam[:,:,None])+np.array([48,30,43])*seam[:,:,None]
    # Short, quiet stitch impressions rather than a conspicuous dotted belt.
    stitch=((x%13)<3)&(np.abs(y-(top-7))<.8)
    a[stitch,:3]=(a[stitch,:3]*.78+np.array([115,83,89])*.22).astype('uint8')
    a[:,:,3]=np.array(alpha)
    return Image.fromarray(a)


def sleeve(im):
    a=np.array(im);alpha=im.getchannel('A');h,w=a.shape[:2];y,x=np.mgrid[:h,:w];u=x/(w-1);v=y/(h-1)
    # Cylindrical sleeve, with tapered compression folds following the elbow.
    light=.64-.27*(1-u)**2-.15*u**5+.018*np.sin(v*8+u*3)
    for offset,amp,width in [(0,-.15,.020),(.032,.065,.024),(.066,-.09,.017),(.086,.035,.019)]:
        fold=v-(.48+.12*(1-u)**1.4+offset)
        light+=amp*np.exp(-(fold/width)**2)*u**1.6
    for ux,vy,slant in [(.15,.78,.46),(.82,.84,-.27)]:
        axis=u-ux-slant*(v-vy)
        light-=.13*np.exp(-(axis/.07)**2-((v-vy)/.14)**2)
        light+=.045*np.exp(-((axis-.07)/.06)**2-((v-vy)/.14)**2)
    light+=.003*np.sin(x*2.1)*np.sin(y*2.1)
    rgb=np.array([29,27,41])+(np.array([83,76,96])-np.array([29,27,41]))*np.clip(light,0,1)[:,:,None]
    # Double stitched inner sleeve seam, discreet against dark cloth.
    seam=.13+.035*np.sin(v*4)
    ink=np.exp(-((u-seam)/.009)**2)*.22
    rgb=rgb*(1-ink[:,:,None])+np.array([21,21,32])*ink[:,:,None]
    stitch=(np.abs(u-seam-.023)<.0016)&((y%22)<5)&(v>.22)&(v<.92)
    rgb[stitch]=[97,84,100]
    cuff=.921-.004*np.cos(np.pi*u)
    m=v>cuff
    q=np.clip((v-cuff)/.079,0,1)
    cl=.50+.22*np.sin(u*np.pi)-.15*q
    cuff_rgb=np.array([112,43,53])+(np.array([193,97,79])-np.array([112,43,53]))*cl[:,:,None]
    rgb=np.where(m[:,:,None],cuff_rgb,rgb)
    for qline,width in [(.941,.0019),(.971,.0019)]:
        weight=np.clip(1-np.abs(v-qline)/width,0,1)
        color=np.array([248,222,187])*(.79+.21*np.sin(np.pi*u))[:,:,None]
        rgb=rgb*(1-weight[:,:,None])+color*weight[:,:,None]
    edge=np.exp(-((v-cuff)/.0019)**2)*.75
    rgb=rgb*(1-edge[:,:,None])+np.array([45,29,43])*edge[:,:,None]
    out=Image.fromarray(np.uint8(np.clip(rgb,0,255))).convert('RGBA');out.putalpha(alpha);return out
