"""Static chart for the existing Markdown report; no network or business writes."""
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties
from pathlib import Path

def draw(r,out):
    peers={x['code']:x for x in r['peers']};sectors={x['industry']:x for x in r['sectors']}
    rows=[x for x in r['candidates'] if peers[x['code']]['return_20d'] is not None and sectors[x['industry']]['return_20d_median'] is not None]
    if not rows:return False
    mac_font = Path('/Library/Fonts/Arial Unicode.ttf')
    font = FontProperties(fname=mac_font) if mac_font.is_file() else FontProperties(
        family=['Noto Sans CJK SC', 'WenQuanYi Zen Hei', 'DejaVu Sans'])
    plt.rcParams.update({'font.family':font.get_name(),'axes.unicode_minus':False})
    fig,ax=plt.subplots(figsize=(11,max(4,1+len(rows)*.8)),dpi=150)
    actual=[peers[x['code']]['return_20d'] for x in rows];med=[sectors[x['industry']]['return_20d_median'] for x in rows];ys=list(range(len(rows)))
    ax.barh([y-.18 for y in ys],actual,height=.32,color='#2363a8',label='候选20日涨幅')
    ax.barh([y+.18 for y in ys],med,height=.32,color='#b36b20',label='同板块20日中位涨幅')
    for values,delta in [(actual,-.18),(med,.18)]:
        for y,v in zip(ys,values):ax.text(v+(.35 if v>=0 else -.35),y+delta,f'{v:+.2f}%',va='center',ha='left' if v>=0 else 'right',fontsize=10)
    ax.set_yticks(ys);ax.set_yticklabels([x['name']+' '+x['code'].split('.')[0]+'\n'+x['industry'] for x in rows],fontproperties=font,fontsize=10);ax.invert_yaxis()
    ax.axvline(0,color='#666',lw=.8);ax.grid(axis='x',alpha=.15);ax.set_axisbelow(True);ax.set_xlabel('相同市场开放日端点 · 前复权涨幅（%）',fontproperties=font)
    ax.set_xlim(min(actual+med+[0])-5,max(actual+med+[0])+5)
    ax.set_title(r['date']+'｜候选与同板块的20日表现',fontproperties=font,loc='left',pad=38)
    ax.legend(loc='lower left',bbox_to_anchor=(0,1.01),ncol=2,prop=font,frameon=False)
    for k in ('top','right'):ax.spines[k].set_visible(False)
    fig.text(.02,.025,'当日申万二级成分、剔ST、含沪深北；缺基准行情不补零。仅观察，不代表未来收益。',fontproperties=font,fontsize=9,color='#555')
    fig.tight_layout(rect=[0,.06,1,1]);fig.savefig(Path(out)/'peer-comparison.png',facecolor='white');plt.close(fig);return True
