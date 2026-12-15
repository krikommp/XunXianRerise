namespace Server;

// Python Random(integer).randrange(2**31), including rejected 32-bit draws.
internal sealed class RefreshRandom
{
    readonly uint[] state=new uint[624];
    int cursor=624;

    internal RefreshRandom(long seed)
    {
        unchecked
        {
            ulong magnitude=seed<0 ? (ulong)-seed : (ulong)seed;
            uint[] key=magnitude>uint.MaxValue ? [(uint)magnitude,(uint)(magnitude>>32)] : [(uint)magnitude];
            state[0]=19650218;
            for(int k=1;k<624;k++) state[k]=1812433253u*Mix(state[k-1])+(uint)k;
            int i=1;
            for(int k=0;k<624+623;k++)
            {
                int j=k%key.Length;
                uint prior=Mix(state[i-1]);
                state[i]=k<624 ? (state[i] ^ prior*1664525u)+key[j]+(uint)j : (state[i] ^ prior*1566083941u)-(uint)i;
                if(++i==624) { state[0]=state[623]; i=1; }
            }
            state[0]=0x80000000;
        }
    }

    static uint Mix(uint value)=>value^(value>>30);

    internal int Draw()
    {
        while(true)
        {
            if(cursor==624)
            {
                for(int i=0;i<624;i++)
                {
                    uint bits=(state[i]&0x80000000u)|(state[(i+1)%624]&0x7fffffffu);
                    state[i]=state[(i+397)%624]^(bits>>1)^((bits&1)==0 ? 0u : 0x9908b0dfu);
                }
                cursor=0;
            }
            uint y=state[cursor++];
            y^=y>>11;
            y^=(y<<7)&0x9d2c5680u;
            y^=(y<<15)&0xefc60000u;
            y^=y>>18;
            if(y<=int.MaxValue) return (int)y;
        }
    }

    internal (int[] Candidates,int[] Markers,int[] Directions) ForRows(IEnumerable<NpcRefreshRow> rows)
    {
        List<int> candidates=[],markers=[],directions=[];
        foreach(var row in rows)
        for(int i=0;i<row.Count;i++)
        {
            if(row.Candidates.Length!=0) candidates.Add(Draw());
            if(row.RandomMarkers && row.XmlMarkers.Length!=0) markers.Add(Draw());
            if(row.Distance>0) directions.Add(Draw());
        }
        return (candidates.ToArray(),markers.ToArray(),directions.ToArray());
    }
}
