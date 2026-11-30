"""Natural-waist proportions, shared by every compiled clothing keyform."""
import numpy as np


def fit(i,xy):
    if i==0:
        # The old silhouette put a 145-unit obi at the ribcage. Lower it to
        # the waist and compress that entire section to a 51-unit waistband.
        # Keep the pleated section close to its original length and narrow
        # its exaggerated bell shape into a softer A-line.
        v=(xy[:,1]+727.5)/1029.
        band=.141
        t=np.clip((v-band)/(1-band),0,1)
        smooth=t*t*(3-2*t)
        scale=.88-.045*smooth
        xy[:,0]=-84+(xy[:,0]+84)*scale
        xy[:,1]=-425+np.where(v<band,v/band*51,
                               51+(v-band)/(1-band)*834)
    elif i==5:
        # A little ease above the tuck, while the shoulders and chest keep
        # their existing landmarks and the hem remains hidden in the skirt.
        t=np.clip((xy[:,1]+750)/400,0,1)
        xy[:,0]+=(xy[:,0]+84)*.025*np.sin(t*np.pi)
        # The old wrap blouse had two long side tails. Tuck those below the
        # new waistband so they cannot protrude down the outside of the skirt.
        below=np.maximum(xy[:,1]+425,0)
        tuck=np.clip(below/145,0,1)
        xy[:,0]=-84+(xy[:,0]+84)*(1-.35*tuck)
        xy[:,1]-=below*.45
    elif i in (72,74):
        # The source model spread the thighs under the very wide high-waist
        # skirt. Keep the concealed hip region inside the narrower drape;
        # restore the original legs completely below the new hem.
        t=np.clip((xy[:,1]+150)/650,0,1)
        ease=t*t*(3-2*t)
        xy[:,0]=-84+(xy[:,0]+84)*(.60+.40*ease)
    return xy
