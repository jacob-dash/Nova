import sys, mimetypes, json, math, io
from pathlib import Path
sys.path.insert(0,'qadeps')
from playwright.sync_api import sync_playwright
from PIL import Image,ImageDraw
repo=Path(__file__).resolve().parents[2]
web=repo/'web'
def run():
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=r'C:/Program Files/Google/Chrome/Application/chrome.exe',headless=True,args=['--enable-unsafe-swiftshader','--use-angle=swiftshader','--autoplay-policy=user-gesture-required'])
        pg=browser.new_page(viewport={'width':660,'height':750},device_scale_factor=1)
        pg.on('pageerror',lambda e:print('pageerror',e));pg.on('console',lambda m:print('console',m.type,m.text[:220]) if m.type in ('error','warning') else None)
        html='''<meta charset=utf-8><style>*{margin:0}body{background:#ded5e0}</style><canvas id="c"></canvas><script src="/vendor/live2dcubismcore.min.js"></script><script src="/vendor/pixi.min.js"></script><script src="/vendor/cubism4.min.js"></script>'''
        def file(route):
            path=route.request.url.split('test/',1)[1].split('?')[0]
            if not path:route.fulfill(body=html,content_type='text/html');return
            f=Path('export',path[6:]) if path.startswith('model/') else web/path
            if f.is_file():route.fulfill(body=f.read_bytes(),content_type=mimetypes.guess_type(f)[0] or 'application/octet-stream')
            else: print('Missing',path);route.fulfill(status=404)
        pg.route('http://nova.test/**',file)
        pg.goto('http://nova.test/')
        print(pg.evaluate("""async () => {
          window.pixi = new PIXI.Application({view: c, width:660,height:750,backgroundAlpha:0,antialias:true,preserveDrawingBuffer:true,autoStart:false});
          window.m=await PIXI.live2d.Live2DModel.from('model/NovaFox.model3.json',{autoUpdate:false,autoInteract:false});
          pixi.stage.addChild(m);window.core=m.internalModel.coreModel;
          window.raw=core.getModel();
          window.capture=(values,scale,y)=>{m.scale.set(scale);m.position.set((660-3300*scale)/2,y);
            for(let i=0;i<raw.parameters.count;i++) raw.parameters.values[i]=raw.parameters.defaultValues[i];
            for(const [id,val] of Object.entries(values)) core.setParameterValueById('Param'+id,val);
            core.update();pixi.renderer.render(pixi.stage);
          };
          return [m.width,m.height,raw.drawables.count,raw.parameters.count, typeof Live2DCubismCore.Moc.prototype.hasMocConsistency, raw.drawables.ids.slice(-3),[...raw.drawables.vertexPositions[12].slice(0,6)],[...raw.drawables.renderOrders.slice(0,8)]];
        }"""))
        print('Native consistency',pg.evaluate("""async()=>Live2DCubismCore.Moc.prototype.hasMocConsistency(await (await fetch('model/NovaFox.moc3')).arrayBuffer())"""))
        if '--wave-preview' in sys.argv:
            import base64
            pg.evaluate("""async()=>{
                pixi.renderer.resize(880,760);
                const manager=m.internalModel.motionManager;
                const motion=await manager.loadMotion('Wave',0);
                window.waveMotion=motion;
                window.queue=new (Object.getPrototypeOf(manager.queueManager).constructor)();
            }""".replace("window.queue=new (Object.getPrototypeOf(manager.queueManager).constructor)();",""))
            facts=pg.evaluate("""()=>({motion:Object.getOwnPropertyNames(Object.getPrototypeOf(waveMotion)),manager:Object.getOwnPropertyNames(Object.getPrototypeOf(m.internalModel.motionManager)),props:Object.keys(m.internalModel.motionManager)})""")
            print(facts)
            pg.evaluate("""async()=>{
                capture({MouthForm:.62,EyeLSmile:.3,EyeRSmile:.3},.225,0);
                m.x=390-1650*.225;
                await m.internalModel.motionManager.startMotion('Wave',0,3);
            }""")
            frames=[]
            for k in range(61):
                data=pg.evaluate("""(tick)=>{
                    const manager=m.internalModel.motionManager;
                    manager.update(core,(tick+1)*.05);
                    core.setParameterValueById('ParamMouthForm',.67);
                    core.setParameterValueById('ParamEyeLOpen',1);
                    core.setParameterValueById('ParamEyeROpen',1);
                    core.update();pixi.renderer.render(pixi.stage);
                    return c.toDataURL('image/png').split(',')[1];
                }""",k)
                im=Image.open(io.BytesIO(base64.b64decode(data))).convert('RGBA')
                bg=Image.new('RGB',im.size,'#f2e9e6');bg.paste(im,mask=im.getchannel('A'))
                frames.append(bg.crop((32,6,868,745)).resize((480,424),Image.Resampling.LANCZOS))
            frames[0].save('wave-preview.gif',save_all=True,append_images=frames[1:],
                           duration=[400]+[50]*59+[550],loop=0,optimize=True)
            return
        if '--arms' in sys.argv:
            sheet=Image.new('RGB',(5*257,2*305),'#eee')
            for n,value in enumerate([0,8,16,23,27,0,8,16,23,30]):
                pg.evaluate('([name,v])=>capture({[name]:v},.255,-110)', ['ArmRA' if n<5 else 'ArmLA',value])
                shot=Image.open(io.BytesIO(pg.screenshot()))
                shot.crop((10,15,650,747)).resize((257,305),Image.Resampling.LANCZOS).save('arm-%02d.png'%n)
                sheet.paste(Image.open('arm-%02d.png'%n),(n%5*257,n//5*305))
            sheet.save('arms.png')
            pg.evaluate('()=>capture({},.76,-880)')
            pg.screenshot(path='seams.png')
            return
        if '--range' in sys.argv:
            inactive=pg.evaluate("""()=>{
              const positions=()=>raw.drawables.vertexPositions.map(x=>new Float32Array(x));
              capture({},.2,0);const neutral=positions(),op=new Float32Array(raw.drawables.opacities);
              return raw.parameters.ids.filter((name,i)=>{
                let changed=false;
                for(const value of [raw.parameters.minimumValues[i],raw.parameters.maximumValues[i]]){
                  capture({[name.slice(5)]:value},.2,0);
                  raw.drawables.vertexPositions.forEach((v,j)=>{for(let k=0;k<v.length;k++){
                    if(!Number.isFinite(v[k]))throw Error(name+' is nonfinite');
                    if(Math.abs(v[k]-neutral[j][k])>.00001)changed=true;
                  }if(Math.abs(raw.drawables.opacities[j]-op[j])>.02)changed=true;});
                }
                return !changed;
              });
            }""")
            print('Unresponsive parameters:',inactive);assert not inactive
            poses=[('left',{'AngleX':-30}),('right',{'AngleX':30}),('up',{'AngleY':30}),('down',{'AngleY':-30}),('low',{'MouthForm':-1,'BrowLY':-1,'BrowRY':-1,'BrowLAngle':-1,'BrowRAngle':-1,'EarL':-.7,'EarR':-.7}),('smile',{'MouthForm':1,'Cheek':1,'EyeLSmile':1,'EyeRSmile':1})]
            sheet=Image.new('RGB',(3*255,2*275),'#eee');dd=ImageDraw.Draw(sheet)
            for i,(name,params) in enumerate(poses):
                pg.evaluate('v=>capture(v,.47,-172)',params)
                im=Image.open(io.BytesIO(pg.screenshot())).crop((55,25,605,610)).resize((240,255),Image.Resampling.LANCZOS)
                x=i%3*255;y=i//3*275;sheet.paste(im,(x,y));dd.text((x+3,y+256),name,fill='black')
            sheet.save('range.jpg');return
        if '--portrait' in sys.argv:
            import base64
            raw=pg.evaluate("""()=>{
              pixi.renderer.resize(1440,1400);
              capture({ArmRA:24.4,AngleZ:-3,AngleX:2,AngleY:1,BodyAngleX:-1,EyeLSmile:.48,EyeRSmile:.48,MouthForm:.91,MouthOpenY:.36,Cheek:.28,EarL:.42,EarR:-.13,TailSway:-.68,TailCurl:.82},.39,0);
              m.x=528-1650*.39;m.y=-18;pixi.renderer.render(pixi.stage);
              return c.toDataURL('image/png').split(',')[1];
            }""")
            im=Image.open(io.BytesIO(base64.b64decode(raw)))
            im=im.crop((0,0,im.width,1260));bounds=im.getchannel('A').getbbox()
            tight=im.crop((max(0,bounds[0]-18),max(0,bounds[1]-23),min(im.width,bounds[2]+18),im.height))
            tight.save('NovaFox-detail.png',optimize=True)
            tight.thumbnail((700,730),Image.Resampling.LANCZOS)
            tight.save('NovaFox-portrait.png',optimize=True)
            print('Portrait',tight.size,'crop',bounds)
            return
        if '--waist' in sys.argv:
            pg.evaluate("""()=>{const visible=core.getDrawableDynamicFlagIsVisible.bind(core);window.hidden=[];core.getDrawableDynamicFlagIsVisible=i=>!hidden.includes(i)&&visible(i);}""")
            sheet=Image.new('RGB',(660*3,750),'#ddd')
            for j,hidden in enumerate([[],[72,74],[5]]):
                pg.evaluate('h=>{window.hidden=h;capture({},.42,-650)}',hidden)
                pg.screenshot(path='waist-%d.png'%j)
                sheet.paste(Image.open('waist-%d.png'%j),(660*j,0))
            sheet.save('waist-diagnostic.jpg');return
        if '--layers' in sys.argv:
            pg.evaluate("""()=>{const visible=core.getDrawableDynamicFlagIsVisible.bind(core); window.hidden=[]; core.getDrawableDynamicFlagIsVisible=i=>!hidden.includes(i)&&visible(i);}""")
            for name,hid in [('all',[]),('noNeck',[11]),('noHairShadow',[50]+list(range(13,20))),('noBrows',[67,68]),('noPin',[69]),('justBody',[i for i in range(77) if i not in [5,6,8,10]])]:
                pg.evaluate('h=>{window.hidden=h;capture({MouthForm:.38},.46,-144)}',hid);pg.screenshot(path='debug-'+name+'.png')
            return
        outputs=[]
        cases=[('full',{},.134,2),('neutral',{'MouthForm':.38},.46,-144),('talk',{'MouthForm':.7,'MouthOpenY':.8,'AngleX':12,'AngleY':4,'TailSway':.7},.46,-144),('wink',{'EyeROpen':0,'EyeRSmile':.9,'MouthForm':1,'Cheek':1,'AngleZ':7},.46,-144),('sleep',{'EyeLOpen':0,'EyeROpen':0,'AngleY':-20,'AngleZ':10,'EarR':-.74,'EarL':-.74,'MouthOpenY':.06},.46,-144),('wave',{'ArmRA':24,'AngleZ':-6,'MouthForm':.8,'MouthOpenY':.46,'TailSway':.74},.25,-9)]
        for name,params,scale,y in cases:
            pg.evaluate('([v,s,y])=>capture(v,s,y)',[params,scale,y]);pg.screenshot(path=name+'.png')
            outputs.append(Image.open(name+'.png').resize((264,300),Image.Resampling.LANCZOS))
        sheet=Image.new('RGB',(264*3,325*2),'#f2eaed');d=ImageDraw.Draw(sheet)
        for j,im in enumerate(outputs):
            x=j%3*264;y=j//3*325;sheet.paste(im,(x,y));d.text((x+5,y+303),cases[j][0],fill='black')
        sheet.save('poses.jpg',quality=93)
        browser.close()
if __name__=='__main__':run()

