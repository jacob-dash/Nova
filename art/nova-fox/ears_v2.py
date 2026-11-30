"""Hand-shaped inner-ear fur, preserving the original animated silhouette."""
import numpy as np
import cv2
from PIL import Image, ImageDraw, ImageFilter


def ear(im, side_id):
    w,h=im.size
    a=np.array(im); alpha=im.getchannel('A')
    rgb=a[:,:,:3].astype(float)
    lum=rgb@np.array([.30,.58,.12]); chroma=rgb.max(2)-rgb.min(2)
    colors=np.array([[75,45,57],[123,73,78],[172,111,101],
                     [218,151,115],[247,191,140],[255,219,175]])
    for k in range(3):a[:,:,k]=np.interp(lum,[0,65,110,155,205,255],colors[:,k])
    # Keep the original brushwork at the outer rim, including the brown tip.
    white=(chroma<50)&(lum>135)
    cream=np.stack([np.interp(lum,[130,255],[192,255]),
                    np.interp(lum,[130,255],[151,243]),
                    np.interp(lum,[130,255],[151,219])],2)
    a[:,:,:3]=np.where(white[:,:,None],cream,a[:,:,:3])
    # Clear the original tuft as one soft cavity before drawing larger fur.
    old=cv2.dilate(white.astype('uint8')*255,np.ones((15,15),np.uint8))
    old=cv2.GaussianBlur(old,(0,0),5).astype(float)/255
    yy,xx=np.mgrid[:h,:w]; old*=np.clip((yy/h-.27)*14,0,1)*np.clip((.87-yy/h)*14,0,1)
    rose=np.stack([218+15*yy/h,160+18*yy/h,145+20*yy/h],2)
    a[:,:,:3]=a[:,:,:3]*(1-old[:,:,None])+rose*old[:,:,None]
    base=Image.fromarray(a); s=3

    # Coordinates are drawn on the left-ear art canvas; the opposite cavity
    # has a slightly broader base and a more forward-set tuft.
    def xy(p):
        x,y=p
        if side_id==52:return (391-.94*x,1.01*y+7)
        return (x,y)
    def samples(start, segments):
        out=[]; t=np.linspace(0,1,32)[:,None]
        p=np.array(start,float)
        for b,c,end in segments:
            b,c,end=np.array(b),np.array(c),np.array(end)
            pts=(1-t)**3*p+3*(1-t)**2*t*b+3*(1-t)*t*t*c+t**3*end
            out.extend(pts);p=end
        return [(xy(p)[0]*s,xy(p)[1]*s) for p in out]
    def region(start,segments,color,opacity=255,blur=0):
        nonlocal base
        mask=Image.new('L',(w*s,h*s));d=ImageDraw.Draw(mask)
        d.polygon(samples(start,segments),fill=opacity)
        mask=mask.resize((w,h),Image.Resampling.LANCZOS)
        if blur:mask=mask.filter(ImageFilter.GaussianBlur(blur))
        p=Image.new('RGBA',(w,h),color);p.putalpha(mask)
        base=Image.alpha_composite(base,p)
    def stroke(start,segments,color,width=1.5):
        nonlocal base
        p=Image.new('RGBA',(w*s,h*s));ImageDraw.Draw(p).line(samples(start,segments),fill=color,width=max(1,round(width*s)),joint='curve')
        base=Image.alpha_composite(base,p.resize((w,h),Image.Resampling.LANCZOS))

    # Broad rose lining, softly shaded beneath the fluffy center.
    region((218,106),[
        ((236,190),(279,230),(318,336)),
        ((360,437),(367,564),(330,634)),
        ((305,688),(254,646),(246,571)),
        ((230,497),(231,425),(244,341)),
        ((253,245),(228,159),(218,106))], '#cf9992',230,2.2)
    region((226,148),[
        ((246,258),(252,315),(263,385)),
        ((275,450),(296,476),(319,497)),
        ((306,395),(264,295),(226,148))], '#e9b8a5',185,5)
    region((255,354),[
        ((269,436),(276,547),(303,623)),
        ((323,660),(338,583),(340,521)),
        ((325,465),(280,397),(255,354))], '#a86c7d',100,10)
    # A rounded plush core joins the bunches into one continuous soft mass.
    region((271,326),[
        ((303,314),(335,372),(343,433)),
        ((362,513),(336,607),(289,639)),
        ((250,646),(230,578),(235,506)),
        ((235,423),(247,357),(271,326))], '#efd9c1',255,2.2)

    def fur_bundle(root,tip,width):
        """A broad curled bundle, with a short tapered curl at its rounded end."""
        nonlocal base
        r=np.array(root,float); tip=np.array(tip,float);v=tip-r
        n=np.array([-v[1],v[0]])/np.linalg.norm(v)*width
        start=r+n*.57
        shape=[(r+v*.12+n*1.18,r+v*.62+n*.95,tip-v*.14+n*.27),
               (tip-v*.05+n*.18,tip-v*.04+n*.09,tip),
               (tip-v*.035-n*.15,tip-v*.16-n*.015,tip-v*.28-n*.09),
               (r+v*.60-n*.74,r+v*.12-n*.80,r-n*.52),
               (r-v*.08-n*.15,r-v*.07+n*.30,start)]
        mask=Image.new('L',(w*s,h*s));ImageDraw.Draw(mask).polygon(samples(start,shape),fill=255)
        mask=mask.resize((w,h),Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(.8))
        m=np.array(mask,dtype=float)/255
        # Directional light and a soft rosy root give each rounded lock volume.
        ry,rx=np.mgrid[:h,:w]; coords=np.stack([rx,ry],2).astype(float)
        if side_id==52:
            coords[:,:,0]=(391-coords[:,:,0])/.94
            coords[:,:,1]=(coords[:,:,1]-7)/1.01
        along=np.sum((coords-r)*v,axis=2)/np.dot(v,v)
        across=np.sum((coords-r)*n,axis=2)/np.dot(n,n)
        domelight=np.exp(-((across-.10)/.72)**2-((along-.58)/.63)**2)
        rootshade=np.exp(-((along-.03)/.26)**2)
        shine=np.clip(.30+.58*domelight-.16*rootshade,0,1)
        col=np.zeros((h,w,4),dtype='uint8')
        for k,(lo,hi) in enumerate(zip([217,182,170],[255,249,228])):
            col[:,:,k]=lo+(hi-lo)*shine
        # Roots dissolve into the core. Ends remain crisp enough to read as fur.
        coverage=np.clip((along+.13)/.36,0,1)
        col[:,:,3]=np.uint8(m*coverage*247)
        # Short soft contact shadows, never drawn as hard dividing lines.
        sh=np.zeros((h,w,4),dtype='uint8');sh[:,:,:3]=[165,119,126]
        shadowmask=mask.filter(ImageFilter.GaussianBlur(4))
        sh[:,:,3]=np.uint8(np.array(shadowmask)*.15*coverage)
        sh=Image.fromarray(sh); shifted=Image.new('RGBA',(w,h));shifted.alpha_composite(sh,(0,5))
        base=Image.alpha_composite(base,shifted)
        base=Image.alpha_composite(base,Image.fromarray(col))

    # Uneven rounded shoulders, with small curling tips, avoid the repeated
    # spear-shaped leaves that read as a fern rather than soft animal fur.
    for args in [
        ((281,426),(253,319),33),
        ((282,433),(294,292),39),
        ((285,456),(333,338),37),
        ((288,482),(355,401),38),
        ((293,515),(356,474),37),
        ((289,550),(345,549),35),
        ((283,564),(315,618),37),
        ((280,565),(266,641),36),
        ((274,541),(229,595),33),
        ((277,510),(220,539),34),
        ((277,476),(225,473),33),
        ((280,437),(235,409),31),
    ]:fur_bundle(*args)

    # A soft top light blends the bases; very short translucent wisps break
    # selected bundle edges without a heavy outline or a repeated comb pattern.
    region((274,370),[
        ((318,397),(329,487),(308,557)),
        ((296,601),(269,588),(257,549)),
        ((241,491),(251,415),(274,370))], '#fff1d7',82,14)
    for root,tip,side in [
        ((263,374),(254,337),-1),((294,364),(304,332),1),
        ((322,409),(339,389),1),((330,479),(347,472),1),
        ((322,548),(340,551),1),((282,602),(276,627),-1),
        ((251,573),(236,590),-1),((245,518),(228,533),-1),
        ((246,456),(230,463),-1),((255,417),(240,411),-1),
    ]:
        p=np.array(root,float);q=np.array(tip,float);d=q-p
        stroke(p,[(p+d*.25+[side*2,0],p+d*.75+[side*2,0],q)],'#fff6e2',.8)
    # Fine, faint root strokes follow the natural outward sweep.
    for root,tip in [((277,424),(266,396)),((290,455),(309,429)),
                     ((272,488),(250,479)),((294,530),(318,518)),
                     ((272,560),(259,580))]:
        p=np.array(root,float);q=np.array(tip,float);d=q-p
        stroke(p,[(p+d*.25,p+d*.75+[2,0],q)],'#dfc5b7',.7)

    base.putalpha(alpha)
    return base
