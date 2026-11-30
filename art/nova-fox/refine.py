"""Final native artwork dispatch for Nova's animated layers."""
from hair_v2 import native_hair
from ears_v2 import ear
import clothes_v3

HAIR_PARTS={45,46,47,48,49,53,54,55,57,59,61,63,65,67,68,70,78}


def finish(i,im):
    if i==5:return clothes_v3.body(im)
    if i==0:return clothes_v3.skirt(im)
    if i in (6,8):return clothes_v3.sleeve(im)
    if i in (51,52):return ear(im,i)
    if i in HAIR_PARTS:return native_hair(i,im)
    return im
