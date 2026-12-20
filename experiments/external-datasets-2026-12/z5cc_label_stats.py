#!/usr/bin/env python3
"""Per-frame statistics of the Z5cc/drowning-detection label set (evaluation-only material).

The repo ships 91 CVAT XMLs under dataset_lifeguard/labels and no video; its dataset_utils/
LifeguardUtils.py rebuilds the clips with yt-dlp from YouTube. No licence file exists, so nothing
here is redistributed: this script only reads the labels where they already are.

    git clone https://github.com/Z5cc/drowning-detection && cd drowning-detection
    python z5cc_label_stats.py --out /tmp/z5cc_clips.json

The numbers it prints are the ones written up in reports/z5cc-labels.md.
"""
import argparse, glob, os, collections, xml.etree.ElementTree as ET, json, statistics

ap = argparse.ArgumentParser(description="Per-frame statistics of the Z5cc label set.")
ap.add_argument("--labels", default="dataset_lifeguard/labels",
                help="directory of CVAT XMLs (default: dataset_lifeguard/labels, relative to the Z5cc checkout)")
ap.add_argument("--out", default="z5cc_clips.json",
                help="where to write the per-clip JSON (default: z5cc_clips.json in the current directory)")
args = ap.parse_args()

labs=sorted(glob.glob(os.path.join(args.labels, '*.xml')))
if not labs:
    raise SystemExit(f"No CVAT XMLs under {args.labels!r}: run this from a Z5cc/drowning-detection checkout, or pass --labels.")
clips=[]; lab=collections.Counter(); boxes=0
for f in labs:
    root=ET.parse(f).getroot()
    name=root.find('.//meta/task/name').text
    frames={}
    for im in root.findall('.//image'):
        fid=int(im.get('id'))
        bl=[b.get('label') for b in im.findall('box')]
        frames[fid]=bl; boxes+=len(bl); lab.update(bl)
    clips.append({"file":os.path.basename(f),"name":name,"n_frames":(max(frames)+1 if frames else 0),
                  "drown_frames":sorted(k for k,v in frames.items() if 'drown' in v),
                  "swim_frames":sorted(k for k,v in frames.items() if 'swim' in v)})
print("clips:",len(clips),"boxes:",boxes,"label counts:",dict(lab))
json.dump(clips,open(args.out,'w'))
print("per-clip JSON written to", args.out)
def runs(fr,gap=5):
    """Merge frame numbers into (start, end) intervals, bridging gaps of at most ``gap`` frames."""
    if not fr: return []
    out=[];s=p=fr[0]
    for x in fr[1:]:
        if x-p<=gap+1: p=x; continue
        out.append((s,p)); s=p=x
    out.append((s,p)); return out
lens=[]; clips_with=0; events=0; cov=[]
for c in clips:
    r=runs(c["drown_frames"])
    if r: clips_with+=1
    events+=len(r); lens+= [b-a+1 for a,b in r]
    if c["n_frames"]: cov.append(len(c["drown_frames"])/c["n_frames"])
print("clips with a drown box:",clips_with,"/",len(clips))
print("drown intervals (gap<=5 frames merged):",events)
lens.sort()
if lens:
    q=lambda p: lens[min(len(lens)-1,int(p*len(lens)))]
    print("interval frames: min %d median %.0f p90 %d max %d"%(lens[0],statistics.median(lens),q(.9),lens[-1]))
    print("interval seconds@30fps: min %.1f median %.1f p90 %.1f max %.1f"%(lens[0]/30,statistics.median(lens)/30,q(.9)/30,lens[-1]/30))
print("share of frames carrying a drown box: median %.2f mean %.2f"%(statistics.median(cov),sum(cov)/len(cov)))
print("clips with zero drown frames:",sum(1 for c in clips if not c["drown_frames"]))
print("clip lengths (frames): min",min(c["n_frames"] for c in clips),"max",max(c["n_frames"] for c in clips))
