import sys
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

folder = Path(sys.argv[1])
data = np.genfromtxt(folder/'eddy-60x60.csv', delimiter=',', names=True, encoding=None, dtype=None)
x = np.unique(data['eddy_x_mm'])
y = np.unique(data['eddy_y_mm'])
heights = data['apparent_height_mm'].reshape(60,60).astype(float)
freq = data['median_frequency_hz'].reshape(60,60)/1000.
dx,dy = x[1]-x[0],y[1]-y[0]
extent=[x[0]-dx/2,x[-1]+dx/2,y[0]-dy/2,y[-1]+dy/2]
fig,axes=plt.subplots(1,2,figsize=(11,6.5),layout='constrained',sharey=True)
for ax, values, title, unit, cmap in zip(axes,[freq,heights],['Raw Eddy frequency','Apparent surface height'],['Frequency (kHz)','Height (mm)'],['viridis','RdBu_r']):
    cm=plt.get_cmap(cmap).copy()
    cm.set_bad('#d3d7da')
    clim={} if ax is axes[0] else dict(vmin=-.35,vmax=.35)
    im=ax.imshow(values,origin='lower',extent=extent,interpolation='nearest',cmap=cm,**clim)
    fig.colorbar(im,ax=ax,location='bottom',shrink=.78,pad=.07,label=unit,extend='both' if clim else 'neither')
    if len(sys.argv)==6:
        left,right,front,back=map(float,sys.argv[2:])
        ax.add_patch(Rectangle((left,front),right-left,back-front,fill=False,edgecolor='black',lw=2.8))
        ax.add_patch(Rectangle((left,front),right-left,back-front,fill=False,edgecolor='white',lw=1.4,ls='--'))
    ax.set_title(title)
    ax.set_xlabel('Eddy X on bed (mm)')
    ax.axhline(0,color='black',alpha=.4,ls=':',lw=.9)
axes[0].set_ylabel('Eddy Y on bed (mm)')
fig.suptitle('Neptune 4  |  Full nozzle-travel Eddy survey\n60 × 60   ·   150 mm/s   ·   nozzle Z2.0 mm',fontsize=15)
fig.supxlabel('Dashed box = proposed working limits     ·     Gray = median frequency outside calibration',fontsize=10)
fig.savefig(folder/'eddy-coverage.png',dpi=175,bbox_inches='tight')
