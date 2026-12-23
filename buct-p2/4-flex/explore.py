"""General table exploration and stratified summaries. Python 3.9+."""
import json, math, statistics, sys
from flow import read


def profile(records, missing=('',None)):
    result={}
    for col in sorted({k for row in records for k in row}):
        values=[row.get(col) for row in records if row.get(col) not in missing]
        numbers=[]
        for v in values:
            try: x=float(v)
            except (ValueError,TypeError,OverflowError): continue
            if math.isfinite(x): numbers.append(x)
        result[col]=dict(present=len(values),distinct=len(set(values)),numeric=len(numbers),
                         numeric_range=[min(numbers),max(numbers)] if numbers else None)
    return result


def pivot(records, keys, measure, reduce=statistics.mean):
    buckets={}
    for row in records:
        key=tuple(row[k] for k in keys)
        buckets.setdefault(key,[]).append(measure(row))
    return [dict(key=list(k),n=len(v),estimate=reduce(v)) for k,v in buckets.items()]

if __name__=='__main__':
    print(json.dumps(profile([r for _,r in read(sys.argv[1])]),ensure_ascii=False,indent=2))
