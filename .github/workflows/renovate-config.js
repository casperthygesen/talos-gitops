module.exports = {
  hostRules: [
    {
      "hostType": 'docker',
      "matchHost": 'ghcr.io',
      "username": process.env.RENOVATE_REPO_OWNER,
      "password": process.env.RENOVATE_PAT_TOKEN,
    }
  ]
}
