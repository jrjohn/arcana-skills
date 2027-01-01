const v=require('../voice.json');const f=+process.argv[2]||.95;console.log([1.2,...v.scenes.map(s=>(s.t+(s.end-s.t)*f).toFixed(2)),v.end+8].join(' '));
