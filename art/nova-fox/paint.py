from source import *
import cv2, sys
from PIL import Image, ImageDraw, ImageFilter
sys.path.insert(0,'qadeps')
from rectpack import newPacker
from revision import paint_part,forelock
from gold import blonde, sleeve, armholes, temple
from refine import finish
from hair_v2 import tuft

def star(draw,x,y,r,fill,outline=None,angle=0):
    pts=[]
    for j in range(8):
        a=j*math.pi/4+angle-math.pi/2; rad=r*(.28 if j%2 else 1)
        pts.append((x+rad*math.cos(a),y+rad*math.sin(a)))
    draw.polygon(pts,fill=fill)
    if outline: draw.line(pts+[pts[0]],fill=outline,width=max(1,round(r*.085)),joint='curve')

def ornament():
    # Brushed gold crescent enamel pin with a star and a short beaded chain.
    s=3; im=Image.new('RGBA',(283*s,133*s))
    def disc(x,y,r,fill):
        d.ellipse(((x-r)*s,(y-r)*s,(x+r)*s,(y+r)*s),fill=fill)
    d=ImageDraw.Draw(im)
    d.line([(54*s,49*s),(174*s,77*s)],fill='#694337',width=9*s)
    d.line([(54*s,48*s),(174*s,76*s)],fill='#dfac65',width=5*s)
    # Crescent silhouette cut out on its own layer, following a quarter tilt.
    mask=Image.new('L',im.size); md=ImageDraw.Draw(mask)
    md.ellipse((58*s,7*s,161*s,110*s),fill=255)
    md.ellipse((81*s,-8*s,171*s,86*s),fill=0)
    outline=mask.filter(ImageFilter.MaxFilter(13))
    im.paste('#6c4337',(0,0,*im.size),outline)
    arr=np.zeros((im.height,im.width,4),np.uint8)
    yy,xx=np.indices(arr.shape[:2]); g=np.clip(.35+.39*np.cos((xx+yy*1.8)/(15*s))+.16*np.cos(yy/(8*s)),0,1)
    for k,(a,b) in enumerate(zip([182,120,66],[255,237,177])):arr[:,:,k]=a+(b-a)*g
    arr[:,:,3]=np.array(mask)
    im=Image.alpha_composite(im,Image.fromarray(arr)); d=ImageDraw.Draw(im)
    d.arc((61*s,10*s,157*s,106*s),75,194,fill='#fff0b1',width=2*s)
    star(d,135*s,51*s,30*s,'#478782','#714235',.16)
    star(d,134*s,48*s,19*s,'#70b6ab',None,.16)
    star(d,134*s,47*s,7*s,'#fff0c5',None,.16)
    return im.resize((283,133),Image.Resampling.LANCZOS)

def paint(i):
    if i==69:return ornament()
    if i==77:
        y,x=np.ogrid[-1:1:17j,-1:1:161j]
        weight=np.maximum(0,1-abs(x)**2)**.47
        ink=np.zeros((17,161,4),np.uint8);ink[:,:,:3]=[147,67,68]
        ink[:,:,3]=np.rint(250*weight*np.exp(-2.9*(y/np.maximum(.08,weight))**2))
        return Image.fromarray(ink)
    im=Image.open('layers/%02d.png'%min(i,75)) if i!=76 else Image.open('layers/12.png')
    rgba=np.asarray(im,dtype='float32')/255
    a=rgba[:,:,3:4]
    rgb=np.clip(rgba[:,:,:3]/np.maximum(a,.005),0,1)
    h,w=rgb.shape[:2]; yy,xx=np.ogrid[:h,:w]; u=xx/w; v=yy/h
    if i==76:
        g=np.zeros((h,w))
        for x in (.235,.76):g+=np.exp(-2*((u-x)/.15)**2-2*((v-.711)/.069)**2)
        out=np.zeros((h,w,4),np.uint8);out[:,:,:3]=(240,103,120);out[:,:,3]=np.minimum(1,g)*118*rgba[:,:,3]
        return Image.fromarray(out)
    hsv=cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    hue,sat,val=cv2.split(hsv)
    if i in {3,45,46,47,48,49,51,52,53,54,55,57,59,61,63,65,67,68,70}:
        # Ginger and cinnamon on the shadow side; retain the painted fur texture.
        warm=np.minimum(1,sat*2.9)*((hue<85)|(hue>325))
        hue=(hue-warm*(11+9*(1-val)))%360
        sat=np.clip(sat*(1+.06*warm),0,1)
        val=val*(1-warm*(.025+.077*(1-val)))
        rgb=cv2.cvtColor(cv2.merge([hue,sat,val]),cv2.COLOR_HSV2RGB)
        if i==3:
            # An irregular brush-shaped cream tip follows the individual locks.
            boundary=.665+.92*(u-.78)+.045*np.sin(61*u)+.021*np.sin(139*u)
            m=np.clip((boundary-v)*125,0,1)*np.clip((u-.64)*8,0,1)
            l=rgb.mean(2)
            cream=np.stack([.74+.26*val,.48+.47*val,.42+.43*val],2)
            rgb=rgb+(cream-rgb)*(m*np.clip((val-.18)*4,0,1))[:,:,None]
    if i in {0,4,5,6,8,10,72,74}:
        # Dyed peacock silk; neutral cloth, skin, stockings and ink keep their tones.
        m=np.clip((sat-.2)*6,0,1)*np.clip((rgb[:,:,0]-rgb[:,:,1]-.057)*10,0,1)*np.clip((rgb[:,:,2]-.46*rgb[:,:,0])*10+.8,0,1)
        if i in (5,6,8,72,74):m*=((hue>315)|(hue<10))*np.clip((.84-val)*8,0,1)
        if i==10:m*=((hue>285)&(hue<345))*(v>.65)
        teal=cv2.cvtColor(cv2.merge([(179+13*(1-val)).astype('float32'),np.clip(sat*.81+.05,0,1),np.clip(val*.95+.045,0,1)]),cv2.COLOR_HSV2RGB)
        if i==0:
            m=np.clip((sat-.06)*9,0,1)*np.clip((hue>290)|(hue<22),0,1)
        if i==4:
            # A vermilion bow with aubergine shadows against the teal obi.
            m=np.ones_like(sat)
            teal=cv2.cvtColor(cv2.merge([((hue*.0+6+9*val)%360).astype('float32'),np.clip(sat*.80+.08,0,1),np.clip(val*1.04+.025,0,1)]),cv2.COLOR_HSV2RGB)
        rgb+= (teal-rgb)*m[:,:,None]
    if i in (29,33):
        # Honey gold below a dark plum iris. Preserve the original iris engraving.
        m=np.clip((v-.04)*1.5,0,1)*sat
        hue=((hue+(52+22*v)*m)%360).astype('float32')
        rgb=cv2.cvtColor(cv2.merge([hue,sat,val]),cv2.COLOR_HSV2RGB)
    result=Image.fromarray(np.uint8(np.clip(np.concatenate([rgb,a],axis=2),0,1)*255+.5))
    if i==12:
        overlay=Image.new('RGBA',result.size); d=ImageDraw.Draw(overlay)
        for flip in [False,True]:
            fx=lambda x: round((1-x if flip else x)*w)
            for poly in [[(.135,.678),(.215,.687),(.291,.706),(.23,.704),(.159,.691)],[(.157,.709),(.215,.718),(.261,.731),(.197,.723),(.173,.718)]]:
                d.polygon([(fx(x),round(y*h)) for x,y in poly],fill=(196,95,80,180))
            for x,y,r in [(.305,.699,2.7),(.284,.728,2),(.34,.713,1.8)]:
                cx=fx(x);cy=y*h;d.ellipse((cx-r,cy-r,cx+r,cy+r),fill=(183,111,83,150))
        result=Image.alpha_composite(result,overlay)
    if i==0:
        # Tiny stitched constellations alternate between the existing hem beads.
        d=ImageDraw.Draw(result)
        for x,y,r in [(.16,.785,11),(.227,.815,6),(.304,.853,9),(.46,.867,13),(.512,.90,5),(.56,.856,8),(.68,.805,11),(.752,.801,6),(.815,.763,10)]:
            if result.getpixel((round(x*w),round(y*h)))[3]>230:star(d,x*w,y*h,r,'#e8c790')
    if i==5:
        # A tiny gold charm hangs at the knot of the blouse's cord.
        d=ImageDraw.Draw(result); cx=.491*w;cy=.27*h
        d.line([(cx,cy-17),(cx,cy+2)],fill='#9b7450',width=3)
        star(d,cx,cy+10,12,'#e8bd79','#956c4e',.06)
    return result

def atlas():
    out=Path('export');out.mkdir(exist_ok=True); placement={}; tiles={}
    pack=newPacker(rotation=False)
    texture_ids=list(range(81))+list(range(83,87))
    for i in texture_ids:
        if i in (6,8): tex=sleeve()
        elif i in (79,80,83,84,85,86): tex=tuft(i)
        else:
            tex=forelock() if i==78 else paint_part(i,paint(i))
            if i==5:tex=armholes(tex)
            if i in (45,46,47,48,49,53,54,55,57,59,61,63,65,67,68,70,78):tex=blonde(tex)
        if i not in (79,80,83,84,85,86):tex=finish(i,tex)
        w,h=tex.size
        uv=by_id[12 if i==76 else i]['uv'] if i<77 and i not in (6,8) else np.array([[0.,0.],[1.,1.]])
        # The source meshes overscan their individual layers. Pack that transparent
        # margin too so no triangle can pick up its neighbour in the atlas.
        scale=.69
        if i in (0,1,2,3,4,5,6,7,8,9,72,73,74,75):scale=.54
        if i in (2,11,13,14,15,16,17,18,19,50,56,58,60,62,64,66,71,73,75,76):scale=.34
        if i in (12,69) or 20<=i<=44 or i>=77:scale=1.
        extent=(np.maximum(1,uv.max(0))-np.minimum(0,uv.min(0)))*[w,h]
        scale=min(scale,2010/max(extent))
        l,t=np.floor(np.minimum(0,uv.min(0))*[w,h]*scale).astype(int)-4
        r,b=np.ceil(np.maximum(1,uv.max(0))*[w,h]*scale).astype(int)+4
        orig=np.array(tex.size); sz=np.maximum(1,np.rint(orig*scale).astype(int))
        tiles[i]=(tex.resize(tuple(sz),Image.Resampling.LANCZOS),l,t)
        placement[i]={'size':sz.tolist(),'offset':[-int(l),-int(t)]}
        pack.add_rect(int(r-l),int(b-t),rid=i)
    for _ in range(8):pack.add_bin(2048,2048)
    pack.pack()
    loc=pack.rect_list();assert len(loc)==len(texture_ids)
    for idx in range(max(z[0] for z in loc)+1):
        page=Image.new('RGBA',(2048,2048))
        for atlas,x,y,w,h,i in loc:
            if atlas!=idx:continue
            im,l,t=tiles[i];page.paste(im,(int(x-l),int(y-t)));placement[i].update(page=idx,x=int(x-l),y=int(y-t))
        page.save(out/('texture_%02d.png'%idx),compress_level=7)
    Path('atlas.json').write_text(json.dumps(placement));print('atlases',idx+1)
if __name__=='__main__':atlas()

