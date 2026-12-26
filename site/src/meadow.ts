// The living meadow: soft clouds, and the painted bushes and grass redrawn as moving ASCII with
// film halation and grain. The painting itself comes from scripts/art/paint.mjs.
// Without WebGL2 the page keeps the plain painting, which is already on screen.

export type MeadowOptions = {
  winter: boolean;
  /** Christmas night, for the end of the page */
  night: boolean;
  art: string;
  map: string;
  /** painting width / height */
  ratio: number;
  /** share of the box the painting may take, from the bottom */
  reach: number;
  /** cloud set: 'hero' fills the sky, 'close' keeps to the sides */
  sky: 'hero' | 'close';
  onPlant: (x: number, y: number) => void;
  onCount: (count: number) => void;
};

export type Meadow = {plant: (buttonTop: number) => void; setPaused: (paused: boolean) => void; destroy: () => void};

const GLYPHS = ['\'', ',', ':', ';', '|', '/', '\\', '!', '(', ')', '*', '@', '&', '%', 'o', '8'];
const FLOWERS_KEY = 'teresis.flowers.v1';
const MAX_BLOOMS = 24;

// Both ends of the page show the same garden, even when storage is disabled.
let garden: number[][] | undefined;
const listeners = new Set<() => void>();

const VERT = `#version 300 es
void main(){vec2 p=vec2((gl_VertexID<<1)&2,gl_VertexID&2);gl_Position=vec4(p*2.-1.,0.,1.);}`;

const NOISE = `
float hash(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float noise(vec2 p){vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);
  return mix(mix(hash(i),hash(i+vec2(1,0)),f.x),mix(hash(i+vec2(0,1)),hash(i+vec2(1,1)),f.x),f.y);}`;

// Clouds are soft, so they are drawn small. Each is a heap of lit spheres roughened by noise.
// R: back density, G: back light, B: front density, A: front light.
const CLOUDS = `#version 300 es
precision highp float;
uniform vec2 uSize;uniform float uTime;uniform vec4 uCloud[6];uniform vec4 uWisp[3];
out vec4 o;
${NOISE}
float fbm(vec2 p){float s=0.,a=.5;for(int i=0;i<5;i++){s+=a*noise(p);p=p*2.03+vec2(11.3,7.7);a*=.52;}return s;}
const vec3 LUMP[8]=vec3[8](vec3(0.,0.,.62),vec3(-.5,.12,.42),vec3(.52,.1,.46),vec3(-.2,-.26,.44),vec3(.24,-.2,.4),vec3(-.84,.24,.27),vec3(.9,.22,.3),vec3(.06,.16,.5));
float heap(vec2 p,vec4 c){
  if(c.z<=0.)return -1.;
  vec2 q=(p-c.xy)/c.z;float k=c.w/c.z/.55;q.y/=k;
  if(abs(q.x)>1.6||abs(q.y)>1.3)return -1.;
  float h=-1.;
  for(int i=0;i<8;i++){
    vec3 l=LUMP[i];float d=length(q-l.xy)/l.z;
    h=max(h,(1.-d*d)*l.z);
  }
  // flat underside
  return h-smoothstep(.2,.52,q.y)*.55;
}
float sky(vec2 p){
  float aspect=uSize.x/uSize.y,h=-1.;
  vec2 warp=vec2(fbm(p*5.-vec2(uTime*.018,0.)),fbm(p*5.+9.1))-.5;
  for(int i=0;i<6;i++){
    vec4 c=uCloud[i];c.x=c.x*aspect+sin(uTime*.03+float(i)*2.1)*.03;
    h=max(h,heap(p+warp*.085,c));
  }
  return h+(fbm(p*14.-vec2(uTime*.03,0.))-.5)*.28;
}
void main(){
  vec2 uv=gl_FragCoord.xy/uSize;uv.y=1.-uv.y;
  float aspect=uSize.x/uSize.y;
  vec2 p=vec2(uv.x*aspect,uv.y);
  float h=sky(p);
  float up=sky(p+vec2(-.016,-.028));
  float light=clamp(.74+(h-up)*1.9,0.,1.);
  float front=-1.,ftop=-1.;
  vec2 warp=vec2(fbm(p*6.+vec2(uTime*.04,0.)),fbm(p*6.+4.7))-.5;
  float n=(fbm(p*15.-vec2(uTime*.05,0.))-.5)*.34;
  for(int i=0;i<3;i++){
    vec4 c=uWisp[i];if(c.z<=0.)continue;c.x=c.x*aspect+sin(uTime*.05+float(i)*3.7)*.07;
    front=max(front,heap(p+warp*.12,c)+n);
    ftop=max(ftop,heap(p+warp*.12+vec2(-.012,-.022),c)+n);
  }
  o=vec4(smoothstep(-.04,.2,h),light,smoothstep(-.22,.55,front),clamp(.78+(front-ftop)*1.6,0.,1.));
}`;

const SCENE = `#version 300 es
precision highp float;
uniform sampler2D uArt,uMap,uGlyphs,uClouds;
uniform bool uWinter,uNight;
uniform vec2 uView,uCell;uniform vec4 uRect;uniform float uDpr,uTime,uLevel;
uniform vec3 uPointer;uniform vec3 uBloom[${MAX_BLOOMS}];
out vec4 o;
${NOISE}
vec3 screenBlend(vec3 a,vec3 b){return 1.-(1.-a)*(1.-b);}
float gust(vec2 p){return noise(vec2(p.x*.0045-uTime*.42,p.y*.012+uTime*.05));}
// Each drifting tile carries one mark from the grass atlas.
float snow(vec2 px,float spacing,float speed){
  vec2 p=(px-vec2(9.*sin(uTime*.45+px.y*.005),speed*uTime))/spacing;
  vec2 tile=floor(p);
  vec2 offset=vec2(hash(tile),hash(tile+17.));
  vec2 uv=(fract(p)-.2-.6*offset)*spacing/uCell+.5;
  if(any(lessThan(uv,vec2(0.)))||any(greaterThan(uv,vec2(1.))))return 0.;
  float glyph=offset.y<.44?10.:offset.y<.8?0.:2.;
  return textureLod(uGlyphs,vec2((glyph+uv.x)/${GLYPHS.length}.,uv.y),0.).a;
}
void main(){
  vec2 px=vec2(gl_FragCoord.x,uView.y*uDpr-gl_FragCoord.y)/uDpr;
  vec2 uvView=px/uView;
  // sky: white under the header, a breath of blue lower down, warm at the horizon
  vec3 col=mix(vec3(1.),vec3(.878,.932,.945),smoothstep(.06,.46,uvView.y));
  col=mix(col,vec3(.992,.964,.89),smoothstep(.52,.76,uvView.y));
  vec4 cl=texture(uClouds,vec2(uvView.x,1.-uvView.y));
  vec3 cloud=mix(vec3(.756,.832,.868),vec3(1.),smoothstep(.2,.92,cl.g));
  cloud=screenBlend(cloud,vec3(.11,.06,.02)*smoothstep(.75,1.,cl.g));
  col=mix(col,cloud,cl.r*.97);
  if(uWinter){
    col=mix(col,vec3(.70,.81,.79),smoothstep(.1,.46,uvView.y)*.66);
    col=mix(col,vec3(.995,.875,.64),smoothstep(.4,.74,uvView.y)*.8);
  }
  if(uNight){
    col=mix(vec3(.047,.169,.122),vec3(.13,.36,.29),smoothstep(.1,.72,uvView.y));
    col=mix(col,vec3(.36,.50,.40),cl.r*cl.g*.2);
    vec2 tile=floor(px/46.);
    vec2 star=(fract(px/46.)-.2-.6*vec2(hash(tile),hash(tile+5.)))*46.;
    float size=hash(tile+11.);
    col=mix(col,vec3(.96,.92,.82),step(.55,size)*(1.-smoothstep(.3,.5+size*.9,length(star)))*(.35+.5*hash(tile+3.))*(1.-smoothstep(.42,.6,uvView.y)));
  }

  // the meadow, cell by cell
  vec2 grid=vec2(uRect.x,uRect.y);
  vec2 id=floor((px-grid)/uCell);
  vec2 centre=grid+(id+.5)*uCell;
  float height=clamp((uRect.y+uRect.w-centre.y)/uRect.w,0.,1.);
  float g=gust(centre);
  float sway=(sin(uTime*1.5+centre.x*.017+centre.y*.011)*.55+(g-.5)*2.4)*mix(4.6,1.3,smoothstep(.22,.62,height));
  vec2 away=centre-uPointer.xy;
  float touch=uPointer.z*exp(-dot(away,away)/5200.);
  sway+=sign(away.x)*touch*13.;
  vec2 disp=vec2(-sway,touch*-3.);
  if(uWinter)disp*=.18;
  vec2 cuv=(centre+disp-uRect.xy)/uRect.zw;
  vec2 fuv=(px+disp-uRect.xy)/uRect.zw;
  float inside=step(0.,fuv.x)*step(fuv.x,1.)*step(0.,fuv.y)*step(fuv.y,1.);
  vec4 cellTex=textureLod(uArt,cuv,uLevel)*inside;
  vec4 fine=textureLod(uArt,fuv,max(0.,uLevel-log2(uCell.x*uDpr)))*inside;
  vec3 data=textureLod(uMap,cuv,0.).rgb*inside;
  float halo=textureLod(uMap,fuv,0.).r*step(0.,fuv.y)*inside;

  float rnd=hash(id+7.);
  float flower=step(.5,data.b);
  // flowers the visitor planted, kept between visits
  float planted=0.;
  float petal=0.,heart=0.;
  for(int i=0;i<${MAX_BLOOMS};i++){
    if(uBloom[i].z<=0.)break;
    vec2 d=(px-uBloom[i].xy)/(uCell.x*2.8);
    if(dot(d,d)>1.1)continue;
    float r=length(d);
    float a=atan(d.y,d.x)*9.+float(i);
    float edge=uWinter?pow(sqrt(abs(d.x))+sqrt(abs(d.y)),2.):r+.24*(1.-cos(a));
    petal=max(petal,1.-smoothstep(.90,.99,edge));
    heart=max(heart,1.-smoothstep(.26,.33,r));
    planted=max(planted,1.-smoothstep(.1,1.,r));
  }

  float cover=cellTex.a;
  vec3 base=cellTex.rgb/max(cellTex.a,.001);
  float lum=dot(base,vec3(.3,.59,.11));
  float glyph;
  if(flower>.5){glyph=rnd<.72?10.:11.;base=mix(base,base.r>base.b*1.9?vec3(1.,.79,.33):vec3(1.,.97,.88),.55);}
  else if(cover<.72){glyph=rnd<.5?0.:1.;}
  else if(data.g>.5){glyph=lum>.5?(rnd<.5?14.:12.):lum>.3?(rnd<.5?12.:13.):(rnd<.4?15.:13.);}
  else{
    float lean=sway+(rnd-.5)*5.;
    glyph=lean>2.?5.:lean<-2.?6.:(rnd<.5?4.:rnd<.68?7.:rnd<.84?9.:8.);
    if(lum<.22&&rnd>.45)glyph=rnd<.72?2.:3.;
  }
  vec2 local=fract((px-grid)/uCell);
  vec2 auv=vec2((glyph+local.x)/${GLYPHS.length}.,local.y);
  float ink=textureLod(uGlyphs,auv,0.).a;
  float bloomInk=textureLod(uGlyphs,auv,2.6).a;

  vec3 paint=fine.rgb/max(fine.a,.001);
  vec3 under=mix(paint,base,.2)*.8;
  vec3 over=lum>.7&&flower<.5?base*.66:screenBlend(base*1.34,vec3(.13,.17,.01));
  if(flower>.5){over=base;}
  vec3 land=mix(under,over,ink);
  // gusts catch the light as they cross
  land*=1.+smoothstep(.52,.86,g)*.17*(1.-flower)+touch*.2;
  // halation on the strokes themselves
  land=screenBlend(land,vec3(1.,.5,.2)*bloomInk*smoothstep(.45,.9,dot(over,vec3(.3,.59,.11)))*.6);
  if(uWinter){
    vec3 frost=mix(base,paint,fine.a);
    land=mix(frost,over,ink*mix(.55,.15,smoothstep(.55,.91,lum)));
    if(flower>.5){
      float light=1.-smoothstep(.24,.52,length(local-.5));
      land=mix(frost,vec3(1.,.82,.4),max(light,ink));
    }
    if(!uNight)halo*=1.-smoothstep(.35,.8,lum);
  }

  float alpha=max(fine.a,ink*smoothstep(.04,.4,cover));
  col=mix(col,land,alpha);
  col=screenBlend(col,vec3(1.,.4,.14)*smoothstep(.12,1.,halo)*mix(.2,.34,alpha));

  // a low wisp of cloud passes in front of the bushes
  if(!uNight)col=mix(col,mix(vec3(.84,.9,.91),vec3(1.),cl.a),cl.b*(uWinter?.18:.6));

  if(uWinter){
    // Keep the type still and let the snow gather at the edges and below the buttons.
    float edge=smoothstep(.18,.46,abs(uvView.x-.5));
    float field=max(edge,smoothstep(.52,.71,uvView.y));
    float flakes=max(snow(px,82.,13.),snow(px,128.,22.));
    col=mix(col,vec3(1.),flakes*field*smoothstep(.12,.44,uvView.y)*.84);
  }
  col=mix(col,uNight?vec3(.95,.72,.27):uWinter?vec3(.82,.52,.1):vec3(1.,.96,.83),petal);
  col=mix(col,uWinter?vec3(1.,.98,.81):vec3(.94,.64,.14),heart);
  col=screenBlend(col,vec3(.9,.45,.13)*planted*.4);
  float grain=hash(px*uDpr*.5+fract(floor(uTime*18.)*.1317)*91.)-.5;
  col+=grain*mix(.032,.11,alpha)*smoothstep(.02,.2,uvView.y);
  o=vec4(col,1.);
}`;

// x, y, half-width, half-height; x as a share of the width, the rest as shares of the height
const SKIES = {
  hero: {
    clouds: [[.06, .4, .34, .19], [.95, .29, .38, .21], [.54, .66, .36, .13], [.8, .56, .2, .1], [0, 0, 0, 0], [0, 0, 0, 0]],
    wisps: [[.05, .78, .25, .11], [.95, .81, .27, .12], [0, 0, 0, 0]],
  },
  close: {
    clouds: [[.04, .34, .34, .2], [.96, .26, .38, .22], [.5, .66, .36, .13], [.77, .55, .18, .1], [.22, .58, .2, .1], [0, 0, 0, 0]],
    wisps: [[.03, .82, .27, .1], [.97, .8, .3, .11], [0, 0, 0, 0]],
  },
};
// On a phone the words need the sky, so the clouds shrink to its edges.
const PHONE = {
  clouds: [[-.04, .5, .2, .11], [1.04, .1, .17, .09], [.55, .66, .22, .08], [1.0, .56, .18, .1], [0, 0, 0, 0], [0, 0, 0, 0]],
  wisps: [[.08, .8, .1, .04], [.94, .84, .11, .045], [0, 0, 0, 0]],
};

function program(gl: WebGL2RenderingContext, frag: string) {
  const p = gl.createProgram()!;
  for (const [type, source] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, frag]] as const) {
    const shader = gl.createShader(type)!;
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader) ?? 'shader');
    gl.attachShader(p, shader);
  }
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) ?? 'link');
  return p;
}

function texture(gl: WebGL2RenderingContext, source: TexImageSource | null, filter: number, width = 0, height = 0) {
  const t = gl.createTexture()!;
  gl.bindTexture(gl.TEXTURE_2D, t);
  if (source) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
  else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
  if (filter === gl.LINEAR_MIPMAP_LINEAR) gl.generateMipmap(gl.TEXTURE_2D);
  return t;
}

async function load(src: string) {
  const image = new Image();
  image.src = src;
  await image.decode();
  return image;
}

function glyphAtlas(cellW: number, cellH: number) {
  const canvas = document.createElement('canvas');
  canvas.width = cellW * GLYPHS.length;
  canvas.height = cellH;
  const g = canvas.getContext('2d')!;
  g.font = `${Math.round(cellH * .96)}px "Fragment Mono", ui-monospace, monospace`;
  g.textAlign = 'center';
  g.textBaseline = 'middle';
  g.fillStyle = '#fff';
  g.strokeStyle = '#fff';
  g.lineWidth = Math.max(.5, cellW * .07);
  GLYPHS.forEach((glyph, i) => {
    g.fillText(glyph, cellW * (i + .5), cellH * .54);
    g.strokeText(glyph, cellW * (i + .5), cellH * .54);
  });
  return canvas;
}

function storedBlooms(): number[][] {
  try {
    const value = JSON.parse(window.localStorage.getItem(FLOWERS_KEY) ?? '[]');
    return Array.isArray(value) ? value.filter((b) => Array.isArray(b) && b.length === 2 && b.every((n) => Number.isFinite(n) && n >= 0 && n <= 1)).slice(-MAX_BLOOMS) : [];
  } catch {
    return [];
  }
}

export async function mountMeadow(canvas: HTMLCanvasElement, options: MeadowOptions): Promise<Meadow | null> {
  const [art, map] = await Promise.all([load(options.art), load(options.map)]);
  await document.fonts.load('16px "Fragment Mono"').catch(() => undefined);
  if (!canvas.isConnected) return null; // A season change can replace the canvas during loading.
  // asked for only now: an opaque context is black until its first frame, which follows at once
  const gl = canvas.getContext('webgl2', {alpha: false, antialias: false, powerPreference: 'low-power'});
  if (!gl) return null;

  const clouds = program(gl, CLOUDS);
  const scene = program(gl, SCENE);
  const at = (p: WebGLProgram, name: string) => gl.getUniformLocation(p, name);

  gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
  const artTexture = texture(gl, art, gl.LINEAR_MIPMAP_LINEAR);
  gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
  const mapTexture = texture(gl, map, gl.LINEAR);
  let atlasTexture: WebGLTexture | null = null;
  let cloudTexture: WebGLTexture | null = null;
  const frameBuffer = gl.createFramebuffer();

  let paused = false;
  let visible = true;
  let raf = 0;
  let last = 0;
  let time = 6;
  let frames = 0;
  const view = {w: 0, h: 0, dpr: 1, cw: 1, ch: 1, smallW: 1, smallH: 1};
  const rect = [0, 0, 1, 1];
  const pointer = {x: -999, y: -999, power: 0, target: 0};
  // blooms are stored as shares of the painting, so they stay put at any size
  garden ??= storedBlooms();

  function resize() {
    // padding is room the page keeps clear under the drawing
    const box = getComputedStyle(canvas);
    const w = canvas.clientWidth;
    const h = canvas.clientHeight - parseFloat(box.paddingTop) - parseFloat(box.paddingBottom);
    if (!w || !h) return;
    view.w = w;
    view.h = h;
    view.dpr = Math.min(1.5, window.devicePixelRatio || 1, Math.sqrt(1800000 / (w * h)));
    canvas.width = Math.round(w * view.dpr);
    canvas.height = Math.round(h * view.dpr);

    const height = Math.min(h * options.reach, (w * 1.2) / options.ratio);
    const width = Math.max(w, height * options.ratio);
    rect[0] = (w - width) / 2;
    rect[1] = h - height;
    rect[2] = width;
    rect[3] = height;

    const cell = w < 640 ? 6 : w < 1100 ? 7 : 8;
    view.cw = cell;
    view.ch = Math.round(cell * 1.45);
    if (atlasTexture) gl!.deleteTexture(atlasTexture);
    atlasTexture = texture(gl!, glyphAtlas(Math.round(view.cw * view.dpr), Math.round(view.ch * view.dpr)), gl!.LINEAR_MIPMAP_LINEAR);

    view.smallW = Math.max(2, Math.round(w * .42));
    view.smallH = Math.max(2, Math.round(h * .42));
    if (cloudTexture) gl!.deleteTexture(cloudTexture);
    cloudTexture = texture(gl!, null, gl!.LINEAR, view.smallW, view.smallH);
    frames = 0;
    draw();
  }

  function draw() {
    if (!view.w || !cloudTexture || !atlasTexture) return;
    const sky = view.w < 640 || view.h > view.w ? PHONE : SKIES[options.sky];
    if (frames++ % 3 === 0) {
      gl!.bindFramebuffer(gl!.FRAMEBUFFER, frameBuffer);
      gl!.framebufferTexture2D(gl!.FRAMEBUFFER, gl!.COLOR_ATTACHMENT0, gl!.TEXTURE_2D, cloudTexture, 0);
      gl!.viewport(0, 0, view.smallW, view.smallH);
      gl!.useProgram(clouds);
      gl!.uniform2f(at(clouds, 'uSize'), view.smallW, view.smallH);
      gl!.uniform1f(at(clouds, 'uTime'), time);
      // The garland hangs where the phone's top cloud would sit.
      const heaps = options.winter && sky === PHONE ? sky.clouds.map((cloud) => cloud[1] < .2 ? [0, 0, 0, 0] : cloud) : sky.clouds;
      gl!.uniform4fv(at(clouds, 'uCloud'), heaps.flat());
      gl!.uniform4fv(at(clouds, 'uWisp'), sky.wisps.flat());
      gl!.drawArrays(gl!.TRIANGLES, 0, 3);
      gl!.bindFramebuffer(gl!.FRAMEBUFFER, null);
    }
    gl!.viewport(0, 0, canvas.width, canvas.height);
    gl!.useProgram(scene);
    gl!.uniform1i(at(scene, 'uWinter'), Number(options.winter));
    gl!.uniform1i(at(scene, 'uNight'), Number(options.night));
    [artTexture, mapTexture, atlasTexture, cloudTexture].forEach((t, unit) => {
      gl!.activeTexture(gl!.TEXTURE0 + unit);
      gl!.bindTexture(gl!.TEXTURE_2D, t);
    });
    gl!.activeTexture(gl!.TEXTURE0);
    ['uArt', 'uMap', 'uGlyphs', 'uClouds'].forEach((name, unit) => gl!.uniform1i(at(scene, name), unit));
    gl!.uniform2f(at(scene, 'uView'), view.w, view.h);
    gl!.uniform2f(at(scene, 'uCell'), view.cw, view.ch);
    gl!.uniform4f(at(scene, 'uRect'), rect[0], rect[1], rect[2], rect[3]);
    gl!.uniform1f(at(scene, 'uDpr'), view.dpr);
    gl!.uniform1f(at(scene, 'uTime'), time);
    gl!.uniform1f(at(scene, 'uLevel'), Math.max(0, Math.log2((view.cw * art.naturalWidth) / rect[2])));
    gl!.uniform3f(at(scene, 'uPointer'), pointer.x, pointer.y, pointer.power);
    const planted = new Float32Array(MAX_BLOOMS * 3);
    garden?.forEach(([u, v], i) => planted.set([rect[0] + u * rect[2], rect[1] + v * rect[3], 1], i * 3));
    gl!.uniform3fv(at(scene, 'uBloom'), planted);
    gl!.drawArrays(gl!.TRIANGLES, 0, 3);
  }

  // Avoid queuing a backlog of full-screen draws on a slow GPU.
  let pending: WebGLSync | null = null;
  function tick(now: number) {
    raf = 0;
    if (paused || reduced.matches || !visible || document.hidden) return;
    if (now - last >= 32) {
      if (pending && gl!.getSyncParameter(pending, gl!.SYNC_STATUS) === gl!.UNSIGNALED) {
        raf = requestAnimationFrame(tick);
        return;
      }
      gl!.deleteSync(pending);
      time += Math.min(.1, (now - last) / 1000);
      last = now;
      pointer.power += (pointer.target - pointer.power) * .12;
      draw();
      pending = gl!.fenceSync(gl!.SYNC_GPU_COMMANDS_COMPLETE, 0);
    }
    raf = requestAnimationFrame(tick);
  }
  function start() {
    if (!raf && !paused && !reduced.matches && visible) {
      last = performance.now();
      raf = requestAnimationFrame(tick);
    }
  }

  const local = (event: PointerEvent) => {
    const box = canvas.getBoundingClientRect();
    return {x: event.clientX - box.left, y: event.clientY - box.top};
  };
  const host = canvas.parentElement ?? canvas;
  const move = (event: PointerEvent) => {
    const {x, y} = local(event);
    pointer.x = x;
    pointer.y = y;
    pointer.target = 1;
  };
  const leave = () => { pointer.target = 0; };
  const plantAtPointer = (event: PointerEvent) => {
    if (event.button !== 0 || (event.target as Element).closest('a,button,input,label,form')) return;
    const {x, y} = local(event);
    const u = (x - rect[0]) / rect[2];
    const v = (y - rect[1]) / rect[3];
    // only the meadow takes flowers, never the sky
    if (u < 0 || u > 1 || v < .55 || v > 1) return;
    plant(u, v);
  };
  function plant(u: number, v: number) {
    garden = [...(garden ?? []), [u, v]].slice(-MAX_BLOOMS);
    try {
      window.localStorage.setItem(FLOWERS_KEY, JSON.stringify(garden));
    } catch {
      // private windows keep the flower for this visit only
    }
    options.onPlant(rect[0] + u * rect[2], rect[1] + v * rect[3]);
    listeners.forEach((refresh) => refresh());
  }
  const refresh = () => {
    options.onCount(garden?.length ?? 0);
    if (visible) draw();
  };
  options.onCount(garden.length);
  listeners.add(refresh);
  host.addEventListener('pointermove', move);
  host.addEventListener('pointerleave', leave);
  host.addEventListener('pointerup', plantAtPointer);

  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  reduced.addEventListener('change', start);
  const resizer = new ResizeObserver(resize);
  resizer.observe(canvas);
  const watcher = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    if (paused || reduced.matches) refresh();
    start();
  });
  watcher.observe(canvas);
  document.addEventListener('visibilitychange', start);
  resize();
  start();

  return {
    plant(buttonTop) {
      // Leave room for the petals above the button even on a short phone.
      const top = canvas.getBoundingClientRect().top + rect[1];
      const limit = (buttonTop - top - view.cw * 3.5) / rect[3];
      const bottom = Math.max(.6, Math.min(.78, limit));
      plant(.23 + Math.random() * .54, .6 + Math.random() * (bottom - .6));
    },
    setPaused(next: boolean) {
      paused = next;
      if (next && raf) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
      start();
    },
    destroy() {
      cancelAnimationFrame(raf);
      gl!.deleteSync(pending);
      for (const t of [artTexture, mapTexture, atlasTexture, cloudTexture]) gl!.deleteTexture(t);
      gl!.deleteFramebuffer(frameBuffer);
      gl!.deleteProgram(scene);
      gl!.deleteProgram(clouds);
      reduced.removeEventListener('change', start);
      listeners.delete(refresh);
      resizer.disconnect();
      watcher.disconnect();
      document.removeEventListener('visibilitychange', start);
      host.removeEventListener('pointermove', move);
      host.removeEventListener('pointerleave', leave);
      host.removeEventListener('pointerup', plantAtPointer);
    },
  };
}
