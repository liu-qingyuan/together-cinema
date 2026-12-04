"""Drive the page's chunked upload contract from a test client."""
import hashlib

from cinema.parallel_upload import CHUNK_SIZE


async def upload(client, name, data):
    """Return the first failing response, or the response of /complete."""
    response = await client.post('/api/uploads', json={'filename': name, 'size': len(data)})
    if response.status != 201:
        return response
    url = '/api/uploads/' + (await response.json())['id']
    for index, offset in enumerate(range(0, len(data), CHUNK_SIZE)):
        chunk = data[offset:offset + CHUNK_SIZE]
        response = await client.put(f'{url}/{index}', data=chunk,
                                    headers={'X-Chunk-SHA256': hashlib.sha256(chunk).hexdigest()})
        if response.status != 200:
            return response
    return await client.post(url + '/complete')
